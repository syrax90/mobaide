"""Tests for terminal sessions that outlive the agent process
(``PERSIST_TERMINAL_SESSIONS``): what ``SessionManager`` does with them when
the agent stops, and what the next agent process takes over at its start.

Each test stands for two agent processes: one ``SessionManager`` starts the
sessions and shuts down, a second one adopts what the holders kept. The
holders are real processes with small stdlib programs as the CLI.

A break here shows as a session that is gone after an agent restart, a session
row that lies about its state, a reply typed into the CLI by the agent, or a
CLI that keeps running with no session row to stop it.
"""
from __future__ import annotations

import asyncio
import os
import signal
import socket
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from mobaide.core import held_pty, hook_settings, session_manager
from mobaide.core import pty_holder as wire
from mobaide.core.held_pty import HeldSessions, HolderRuntime
from mobaide.core.models import SessionConfig, SessionKind, SessionState
from mobaide.core.session import TerminalSession
from mobaide.core.session_manager import (
    MaxSessionsError,
    SessionManager,
    _restore_session,
)

from .conftest import skip_if_not_linux
from .held_pty_support import (
    SLEEPER,
    detached_holder,
    ended_pid,
    holder_hello,
    make_runtime,
    no_fallback,
    pid_alive,
    python_child,
    recorded_output,
    wait_until,
    write_holder_record,
)
from .test_pty_holder import _spec as _holder_spec

pytestmark = [skip_if_not_linux, pytest.mark.timeout(60)]

_PORT = 8765
_FIRST_TOKEN = "hook-token-of-the-first-agent"
_SECOND_TOKEN = "hook-token-of-the-second-agent"

# Sets a title and prints; prints again on SIGUSR1; echoes each input line.
_CLI = r"""
import os, signal, sys
signal.signal(signal.SIGUSR1, lambda *_: os.write(1, b"GAP-OUTPUT\r\n"))
os.write(1, b"\x1b]0;my title\x07BEFORE-OUTPUT\r\n")
for line in sys.stdin:
    print("ECHO:" + line.strip(), flush=True)
"""

# On SIGUSR1 asks the terminal three questions and reports its state. Every
# byte that then arrives on its terminal comes back as ``IN:<hex>;``.
_ASKING_CLI = r"""
import os, signal, tty
tty.setraw(0)
QUESTIONS = (
    b"\x1b[c"
    b"\x1b]7501;?\x07"
    b"\x1b]11;?\x07"
    b"\x1b]7501;state=working:app=codex\x07"
    b"QUESTIONS-SENT"
)
signal.signal(signal.SIGUSR1, lambda *_: os.write(1, QUESTIONS))
os.write(1, b"READY")
while True:
    data = os.read(0, 1024)
    if not data:
        break
    os.write(1, b"IN:" + data.hex().encode() + b";")
"""


def _says_on_signal(said: bytes) -> list[str]:
    """A CLI that writes ``said`` to its terminal when it gets SIGUSR1."""
    return python_child(
        "import os, signal, time\n"
        f"signal.signal(signal.SIGUSR1, lambda *_: os.write(1, {said!r} + b'SAID'))\n"
        "os.write(1, b'READY')\n"
        "while True:\n"
        "    time.sleep(300)\n"
    )


def _hooks_dir(runtime: HolderRuntime) -> Path:
    return hook_settings.persistent_hooks_dir(runtime.prefix, _PORT)


def _held(runtime: HolderRuntime, token: str) -> HeldSessions:
    return HeldSessions(
        runtime=runtime,
        fallback_factory=no_fallback,
        hook_token=token,
        hook_port=_PORT,
        hooks_dir=_hooks_dir(runtime),
    )


def _agent(runtime: HolderRuntime, token: str, **kwargs: object) -> SessionManager:
    """The session manager of one agent process."""
    return SessionManager(held_sessions=_held(runtime, token), **kwargs)  # type: ignore[arg-type]


def _config(session_id: str, command: list[str], **fields: object) -> SessionConfig:
    return SessionConfig(
        session_id=session_id,
        command=command,
        rows=24,
        cols=80,
        scrollback_size=100,
        kind=fields.pop("kind", SessionKind.SHELL),  # type: ignore[arg-type]
        startup_stall_seconds=0,
        **fields,  # type: ignore[arg-type]
    )


async def _eventually(predicate: Callable[[], object], timeout: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        assert loop.time() < deadline, f"condition not met within {timeout}s"
        await asyncio.sleep(0.02)


async def _output_until(
    session: TerminalSession, done: Callable[[bytes], bool], timeout: float = 10.0,
) -> bytes:
    """The session's live output up to the read that makes ``done`` true."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    output = bytearray()
    while not done(bytes(output)):
        event = await asyncio.wait_for(
            session.event_queue.get(), timeout=max(deadline - loop.time(), 0.01),
        )
        if event.event_type == "output" and event.data:
            output += event.data
    return bytes(output)


def _queued_event_types(session: TerminalSession) -> list[str]:
    types: list[str] = []
    while True:
        try:
            types.append(session.event_queue.get_nowait().event_type)
        except asyncio.QueueEmpty:
            return types


async def _the_session(agent: SessionManager, session_id: str) -> TerminalSession:
    session = await agent.get_session(session_id)
    assert isinstance(session, TerminalSession)
    return session


def _typed_bytes(output: bytes) -> bytes:
    """What ``_ASKING_CLI`` says arrived on its terminal."""
    hex_parts = [part.split(b";")[0] for part in output.split(b"IN:")[1:]]
    return bytes.fromhex(b"".join(hex_parts).decode())


class TestAgentStop:
    async def test_shutdown_lets_go_of_held_sessions_and_stops_the_others(
        self, runtime: HolderRuntime,
    ) -> None:
        agent = _agent(runtime, _FIRST_TOKEN)
        held = await agent.create_session(_config("held", SLEEPER))
        # A command that runs to its end (a CLI sign-in) stays in the agent.
        plain = await agent.create_session(_config("plain", SLEEPER, exits_when_done=True))
        assert isinstance(held, TerminalSession) and isinstance(plain, TerminalSession)
        assert (held.is_held, plain.is_held) == (True, False)
        held_pid, plain_pid = held.pid, plain.pid
        assert held_pid is not None and plain_pid is not None

        await agent.shutdown()

        await _eventually(lambda: not pid_alive(plain_pid))
        assert pid_alive(held_pid)
        assert agent.list_sessions() == []
        assert holder_hello(runtime.socket_path("held"))["exit_status"] is None

    async def test_a_deliberate_stop_still_ends_the_cli_and_its_holder(
        self, runtime: HolderRuntime,
    ) -> None:
        agent = _agent(runtime, _FIRST_TOKEN)
        session = await agent.create_session(_config("s1", SLEEPER))
        pid = session.pid
        assert pid is not None

        await agent.stop_session("s1")

        await _eventually(lambda: not pid_alive(pid))
        await _eventually(lambda: list(runtime.socket_dir.iterdir()) == [])


class TestCreateThatIsCancelled:
    async def test_the_holder_it_was_starting_does_not_keep_a_cli_no_session_shows(
        self, runtime: HolderRuntime,
    ) -> None:
        held = _held(runtime, _FIRST_TOKEN)
        config = _config("s1", SLEEPER)
        backend = held.backend_for(config)
        assert backend is not None
        # The start of a holder runs in a worker thread, which nothing can
        # stop: hold it until the create is cancelled.
        entered, go_on = threading.Event(), threading.Event()
        start_holder = backend.spawn

        def held_up(*args: object, **kwargs: object) -> None:
            entered.set()
            assert go_on.wait(30.0)
            start_holder(*args, **kwargs)  # type: ignore[arg-type]

        backend.spawn = held_up  # type: ignore[method-assign]
        session = TerminalSession(config, backend=backend, hook_token=_FIRST_TOKEN)
        create = asyncio.create_task(session.start())
        try:
            await _eventually(entered.is_set)

            create.cancel()
            with pytest.raises(asyncio.CancelledError):
                await create
        finally:
            go_on.set()

        await _eventually(lambda: backend.get_pid() is not None)
        pid = backend.get_pid()
        assert pid is not None
        await _eventually(lambda: not pid_alive(pid))
        await _eventually(lambda: list(runtime.socket_dir.iterdir()) == [])


class TestSessionThatFailedInTheAgent:
    async def test_the_liveness_check_ends_the_cli_that_its_holder_still_runs(
        self, runtime: HolderRuntime,
    ) -> None:
        agent = _agent(runtime, _FIRST_TOKEN)
        try:
            session = await agent.create_session(_config("s1", _says_on_signal(b"")))
            assert isinstance(session, TerminalSession) and session.is_held
            pid = session.pid
            assert pid is not None
            await _output_until(session, lambda seen: b"READY" in seen)

            # The session fails in the agent on the next output. Its CLI is
            # in the holder, and runs on.
            def fails(_data: bytes) -> None:
                raise RuntimeError("the agent failed on this output")

            session._append_ring = fails  # type: ignore[method-assign]
            os.kill(pid, signal.SIGUSR1)
            await _eventually(lambda: session.state is SessionState.CRASHED)
            assert pid_alive(pid)

            await agent._check_liveness()

            # The row is gone, so nothing could stop the CLI any more, and
            # the next agent start would bring it back.
            assert agent.list_sessions() == []
            await _eventually(lambda: not pid_alive(pid))
            await _eventually(lambda: list(runtime.socket_dir.iterdir()) == [])
        finally:
            await agent.shutdown()


class TestTakeOver:
    async def test_the_next_agent_process_shows_the_session_as_it_was(
        self, runtime: HolderRuntime, holder_home: Path,
    ) -> None:
        config = _config(
            "s1",
            python_child(_CLI),
            cwd=str(holder_home),
            kind="custom_0123456789ab",
            kind_label="My agent",
            project_name="demo",
            worktree_branch="feature/keep",
            worktree_workspace="demo",
        )
        first_held = _held(runtime, _FIRST_TOKEN)
        before = TerminalSession(
            config, backend=first_held.backend_for(config), hook_token=_FIRST_TOKEN,
        )
        await before.start()
        await _output_until(before, lambda seen: b"BEFORE-OUTPUT" in seen)
        await _eventually(lambda: before.to_info().title == "my title")
        before.set_attention("ended", exit_reason="prompt_input_exit")
        info_before = before.to_info()
        assert info_before.pid is not None
        await before.detach()
        first_held.release()

        # While no agent runs, the CLI goes on and the holder records it.
        os.kill(info_before.pid, signal.SIGUSR1)
        recorded_output(runtime.socket_path("s1"), b"GAP-OUTPUT")

        created: list[object] = []
        second = _agent(runtime, _SECOND_TOKEN, on_session_created=created.append)
        try:
            adopted = await second.adopt_held_sessions()

            assert adopted == frozenset({"s1"})
            assert second.list_sessions() == [info_before]
            session = await _the_session(second, "s1")
            assert created == [session]
            assert session.is_held
            assert session.adopted_hook_token == _FIRST_TOKEN
            # The user was told already: no new push, and no startup watchdog
            # for a CLI that started long ago.
            assert "attention" not in _queued_event_types(session)
            assert session._stall_task is None
            ring = session.get_ring()
            assert (ring.count(b"BEFORE-OUTPUT"), ring.count(b"GAP-OUTPUT")) == (1, 1)
            assert ring.index(b"BEFORE-OUTPUT") < ring.index(b"GAP-OUTPUT")

            await session.write(b"ping\n")
            await _output_until(session, lambda seen: b"ECHO:ping" in seen)

            await second.stop_session("s1")
            await _eventually(lambda: not pid_alive(info_before.pid))
        finally:
            await second.stop_all()

    @pytest.mark.parametrize(
        "filter_slice_bytes", [None, 5], ids=["in_one_slice", "cut_across_slices"],
    )
    async def test_recorded_terminal_questions_are_dropped_and_never_answered(
        self,
        runtime: HolderRuntime,
        monkeypatch: pytest.MonkeyPatch,
        filter_slice_bytes: int | None,
    ) -> None:
        if filter_slice_bytes is not None:
            # The recorded output goes through the filters in slices: a
            # question can lie across two of them.
            monkeypatch.setattr(
                "mobaide.core.session._HISTORY_FILTER_SLICE_BYTES", filter_slice_bytes,
            )
        first = _agent(runtime, _FIRST_TOKEN)
        started = await first.create_session(
            _config("s1", python_child(_ASKING_CLI), kind=SessionKind.CODEX)
        )
        assert isinstance(started, TerminalSession)
        await _output_until(started, lambda seen: b"READY" in seen)
        pid = started.pid
        assert pid is not None
        await first.shutdown()
        os.kill(pid, signal.SIGUSR1)
        recorded_output(runtime.socket_path("s1"), b"QUESTIONS-SENT")

        second = _agent(runtime, _SECOND_TOKEN)
        try:
            assert await second.adopt_held_sessions() == frozenset({"s1"})
            session = await _the_session(second, "s1")

            # A client's emulator would answer a question left in the replay.
            ring = session.get_ring()
            assert b"QUESTIONS-SENT" in ring
            for question in (b"\x1b[c", b"\x1b]7501;?", b"\x1b]11;?"):
                assert question not in ring
            # The recorded report says what the CLI does now, and alerts nobody.
            info = session.to_info()
            assert (info.activity, info.attention) == ("working", None)
            assert "attention" not in _queued_event_types(session)

            # The CLI stopped waiting for answers long ago: one written now
            # would arrive as typed input, ahead of this.
            await session.write(b"ping")
            output = await _output_until(
                session, lambda seen: _typed_bytes(seen).endswith(b"ping")
            )
            assert _typed_bytes(output) == b"ping"
        finally:
            await second.stop_all()

    @pytest.mark.parametrize(
        ("stored", "report", "attention"),
        [
            ("awaiting_permission", b"\x1b]7501;state=working:app=codex\x07", None),
            (
                "awaiting_permission",
                b"\x1b]7501;state=blocked:kind=permission:app=codex\x07",
                "awaiting_permission",
            ),
            ("awaiting_permission", b"", "awaiting_permission"),
            (
                None,
                b"\x1b]7501;state=blocked:kind=permission:app=codex\x07",
                "awaiting_permission",
            ),
            (None, b"\x1b]7501;state=blocked:kind=auth:app=codex\x07", None),
        ],
        ids=[
            "prompt_answered",
            "prompt_still_open",
            "no_report",
            "prompt_opened_meanwhile",
            "sign_in_wait_meanwhile",
        ],
    )
    async def test_the_session_row_follows_what_the_cli_said_while_no_agent_ran(
        self,
        runtime: HolderRuntime,
        stored: str | None,
        report: bytes,
        attention: str | None,
    ) -> None:
        first = _agent(runtime, _FIRST_TOKEN)
        started = await first.create_session(
            _config(
                "s1",
                _says_on_signal(b"\x1b]0;title set later\x07" + report),
                kind=SessionKind.CODEX,
            )
        )
        assert isinstance(started, TerminalSession)
        await _output_until(started, lambda seen: b"READY" in seen)
        if stored is not None:
            started.set_attention(stored)
        pid = started.pid
        assert pid is not None
        await first.shutdown()
        os.kill(pid, signal.SIGUSR1)
        recorded_output(runtime.socket_path("s1"), b"SAID")

        second = _agent(runtime, _SECOND_TOKEN)
        try:
            assert await second.adopt_held_sessions() == frozenset({"s1"})
            session = await _the_session(second, "s1")

            info = session.to_info()
            # A badge for a prompt that was answered meanwhile would stay
            # until the next prompt: nothing else clears it. A prompt that
            # opened meanwhile gets its badge, and no alert for the past.
            assert (info.title, info.attention) == ("title set later", attention)
            assert "attention" not in _queued_event_types(session)
        finally:
            await second.stop_all()

    async def test_take_over_does_not_wait_for_the_threads_that_quiet_sessions_hold(
        self, runtime: HolderRuntime,
    ) -> None:
        # Every running session keeps one thread of the loop's default
        # executor in a PTY read. With enough quiet sessions none is free.
        loop = asyncio.get_running_loop()
        quiet = threading.Event()
        readers = ThreadPoolExecutor(max_workers=4)
        for _ in range(4):
            readers.submit(quiet.wait)
        loop.set_default_executor(readers)
        second = _agent(runtime, _SECOND_TOKEN)
        try:
            first = _agent(runtime, _FIRST_TOKEN)
            started = await asyncio.wait_for(
                first.create_session(_config("s1", SLEEPER)), timeout=10.0,
            )
            assert started.is_held
            await asyncio.wait_for(first.shutdown(), timeout=10.0)

            adopted = await asyncio.wait_for(second.adopt_held_sessions(), timeout=10.0)

            assert adopted == frozenset({"s1"})
        finally:
            quiet.set()
            await second.stop_all()

    async def test_the_readers_of_quiet_sessions_leave_the_default_threads_to_the_agent_start(
        self, runtime: HolderRuntime,
    ) -> None:
        # What the agent start runs after the take-over (the update check,
        # the relay's name lookup) waits for a thread of the loop's default
        # executor. Here there are fewer of those than kept sessions.
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
        kept = ["s1", "s2", "s3"]
        first = _agent(runtime, _FIRST_TOKEN)
        for session_id in kept:
            await first.create_session(_config(session_id, SLEEPER))
        await first.shutdown()

        second = _agent(runtime, _SECOND_TOKEN)
        try:
            # Each session taken over reads from now on, and gets no output.
            assert await second.adopt_held_sessions() == frozenset(kept)

            ran_in = await asyncio.wait_for(
                asyncio.to_thread(threading.get_ident), timeout=10.0,
            )

            assert ran_in != threading.get_ident()
        finally:
            # A stop needs default threads too: without spare ones, a failure
            # above would show as a test that hangs.
            loop.set_default_executor(ThreadPoolExecutor())
            await second.stop_all()

    async def test_a_session_whose_cli_ended_meanwhile_is_gone(
        self, runtime: HolderRuntime,
    ) -> None:
        first = _agent(runtime, _FIRST_TOKEN)
        started = await first.create_session(_config("s1", SLEEPER))
        pid = started.pid
        assert pid is not None
        hook_file = hook_settings.write_session_hooks(
            "s1", _PORT, _FIRST_TOKEN, hooks_dir=_hooks_dir(runtime),
        )
        await first.shutdown()
        os.kill(pid, signal.SIGKILL)
        await asyncio.to_thread(
            wait_until,
            lambda: holder_hello(runtime.socket_path("s1"))["exit_status"] is not None,
        )

        second = _agent(runtime, _SECOND_TOKEN)
        adopted = await second.adopt_held_sessions()

        assert adopted == frozenset()
        assert second.list_sessions() == []
        assert not hook_file.exists()
        await _eventually(lambda: list(runtime.socket_dir.iterdir()) == [])

    async def test_adopted_sessions_count_toward_the_cap_and_are_never_ended_for_it(
        self, runtime: HolderRuntime,
    ) -> None:
        first = _agent(runtime, _FIRST_TOKEN)
        pids = []
        for session_id in ("s1", "s2"):
            session = await first.create_session(_config(session_id, SLEEPER))
            pids.append(session.pid)
        await first.shutdown()

        second = _agent(runtime, _SECOND_TOKEN, max_sessions=1)
        try:
            adopted = await second.adopt_held_sessions()

            assert adopted == frozenset({"s1", "s2"})
            assert all(pid_alive(pid) for pid in pids)
            assert {info.state for info in second.list_sessions()} == {SessionState.RUNNING}
            # The hooks of these sessions still send the first agent's token.
            assert (await _the_session(second, "s1")).adopted_hook_token == _FIRST_TOKEN
            with pytest.raises(MaxSessionsError):
                await second.create_session(_config("s3", SLEEPER))
        finally:
            await second.stop_all()

    async def test_the_session_list_keeps_its_order_whichever_take_over_ends_first(
        self, runtime: HolderRuntime, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Ids whose order in the holder folder is not the order of creation.
        created = ["s2", "s3", "s1"]
        first = _agent(runtime, _FIRST_TOKEN)
        for session_id in created:
            await first.create_session(_config(session_id, SLEEPER))
        await first.shutdown()
        # The take-over of the oldest session ends after the two others.
        take_over = TerminalSession.adopt
        younger_taken: list[str] = []
        all_younger_taken = asyncio.Event()

        async def oldest_ends_last(session: TerminalSession, **stored: object) -> None:
            if session.session_id == created[0]:
                await asyncio.wait_for(all_younger_taken.wait(), timeout=10.0)
            await take_over(session, **stored)  # type: ignore[arg-type]
            if session.session_id != created[0]:
                younger_taken.append(session.session_id)
                if len(younger_taken) == len(created) - 1:
                    all_younger_taken.set()

        monkeypatch.setattr(TerminalSession, "adopt", oldest_ends_last)

        second = _agent(runtime, _SECOND_TOKEN)
        try:
            await second.adopt_held_sessions()

            assert [info.session_id for info in second.list_sessions()] == created
        finally:
            await second.stop_all()


class TestHoldersThatAreNotTakenOver:
    async def test_a_holder_of_another_agent_is_left_alone(
        self, runtime: HolderRuntime, holder_home: Path,
    ) -> None:
        theirs = make_runtime(
            holder_home, namespace="another-agent", socket_dir=runtime.socket_dir,
        )
        pid = detached_holder(theirs, "s1")

        adopted = await _agent(runtime, _SECOND_TOKEN).adopt_held_sessions()

        assert adopted == frozenset()
        assert pid_alive(pid)
        assert holder_hello(theirs.socket_path("s1"))["exit_status"] is None

    async def test_a_holder_of_an_unknown_protocol_version_is_ended(
        self, runtime: HolderRuntime, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        first = _agent(runtime, _FIRST_TOKEN)
        pid = (await first.create_session(_config("s1", SLEEPER))).pid
        assert pid is not None
        await first.shutdown()
        # The next agent release speaks another holder protocol.
        monkeypatch.setattr(session_manager, "SUPPORTED_PROTOCOLS", frozenset({99}))

        second = _agent(runtime, _SECOND_TOKEN)
        adopted = await second.adopt_held_sessions()

        assert adopted == frozenset()
        assert second.list_sessions() == []
        await _eventually(lambda: not pid_alive(pid))
        await _eventually(lambda: list(runtime.socket_dir.iterdir()) == [])

    @pytest.mark.parametrize("named", ["s1", "../outside"], ids=["another_session", "a_path"])
    async def test_a_holder_that_names_a_session_its_socket_was_not_made_for_is_ended(
        self, runtime: HolderRuntime, monkeypatch: pytest.MonkeyPatch, named: str,
    ) -> None:
        # The id a holder gives names the session's hook file. A file in the
        # hooks folder, and one that "../outside" would name.
        in_folder = hook_settings.write_session_hooks(
            "s1", _PORT, _FIRST_TOKEN, hooks_dir=_hooks_dir(runtime),
        )
        outside = _hooks_dir(runtime).parent / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        # A holder thread sees a signal to its CLI on the next turn of its loop.
        monkeypatch.setattr(wire, "IDLE_TICK_SECONDS", 0.02)
        held_pty.prepare_socket_dir(runtime.socket_dir)
        holder = wire.PtyHolder(
            _holder_spec(
                runtime.prefix,
                runtime.socket_dir,
                SLEEPER,
                session_id=named,
                namespace=runtime.namespace,
                meta=_stored(session_id=named, command=SLEEPER, kind="shell"),
            )
        )
        pid = holder.start()["child_pid"]
        running = threading.Thread(target=holder.run, daemon=True)
        running.start()
        assert [path.name for path in runtime.socket_dir.glob("*.sock")] != [f"{named}.sock"]

        second = _agent(runtime, _SECOND_TOKEN)
        try:
            adopted = await second.adopt_held_sessions()

            assert adopted == frozenset()
            assert second.list_sessions() == []
            await _eventually(lambda: not pid_alive(pid))
            await _eventually(lambda: not running.is_alive())
            assert in_folder.exists() and outside.exists()
        finally:
            await second.stop_all()

    @pytest.mark.parametrize(
        "meta",
        [
            {"session_id": "s1", "kind": "shell"},
            {
                "session_id": "s1",
                "command": ["codex"],
                "kind": "shell",
                "created_at": "2026-11-29T10:00:00+00:00",
                "scrollback_size": float("inf"),
            },
        ],
        ids=["no_command", "number_out_of_range"],
    )
    async def test_a_holder_with_unusable_metadata_is_ended(
        self, runtime: HolderRuntime, meta: dict[str, object],
    ) -> None:
        # Whatever the stored data makes the agent raise: the CLI must not
        # run on with no session row to stop it.
        pid = detached_holder(runtime, "s1", meta=meta)

        second = _agent(runtime, _SECOND_TOKEN)
        adopted = await second.adopt_held_sessions()

        assert adopted == frozenset()
        assert second.list_sessions() == []
        await _eventually(lambda: not pid_alive(pid))

    async def test_holders_that_do_not_answer_neither_hold_up_nor_cost_the_others(
        self, runtime: HolderRuntime, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        first = _agent(runtime, _FIRST_TOKEN)
        await first.create_session(_config("s1", SLEEPER))
        await first.shutdown()
        # Three holders whose process runs (this one stands for it). One
        # takes the connection and says nothing, one is too busy to take it,
        # one answers with a HELLO that no parser gets through.
        silent_path, silent = _socket_of_a_holder(runtime, "silent", os.getpid(), listens=True)
        busy_path, _ = _socket_of_a_holder(runtime, "busy", os.getpid(), listens=False)
        garbled_path, garbled = _socket_of_a_holder(runtime, "garbled", os.getpid(), listens=True)
        garbled.settimeout(10.0)
        answered: list[socket.socket] = []

        def answer_garbled() -> None:
            conn, _ = garbled.accept()
            answered.append(conn)
            conn.sendall(wire.encode_frame(wire.FRAME_HELLO, b"[" * 100_000))

        answering = threading.Thread(target=answer_garbled, daemon=True)
        answering.start()
        # What a holder that was killed leaves behind.
        stale_path, _ = _socket_of_a_holder(runtime, "stale", ended_pid(), listens=False)
        monkeypatch.setattr(held_pty, "HELLO_TIMEOUT_SECONDS", 0.5)

        second = _agent(runtime, _SECOND_TOKEN)
        try:
            adopted = await asyncio.wait_for(second.adopt_held_sessions(), timeout=10.0)

            assert adopted == frozenset({"s1"})
            # The files of a holder that is gone go. A holder that runs keeps
            # its files: without its socket file it would end its CLI.
            assert not stale_path.exists()
            assert not Path(wire.record_path(str(stale_path))).exists()
            for path in (silent_path, busy_path, garbled_path):
                assert path.exists(), path.name
                assert Path(wire.record_path(str(path))).exists(), path.name
        finally:
            answering.join(10.0)
            for sock in (silent, garbled, *answered):
                sock.close()
            await second.stop_all()

    @pytest.mark.parametrize(
        ("started_by", "taken_over_by", "adopted"),
        [("0.9.0", None, False), (None, "0.9.0", False), ("0.9.0", "0.9.1", True)],
        ids=[
            "source_run_and_installed_agents_session",
            "installed_agent_and_source_runs_session",
            "installed_agent_after_an_update",
        ],
    )
    async def test_a_session_of_the_other_kind_of_agent_is_left_alone(
        self,
        runtime: HolderRuntime,
        started_by: str | None,
        taken_over_by: str | None,
        adopted: bool,
    ) -> None:
        # On macOS a source run shares the state folder and the default port,
        # and so the holder folder, with the installed agent. The two have
        # different pairings: the sessions of one, and their output, must not
        # show up in the other.
        first = _agent(replace(runtime, release=started_by), _FIRST_TOKEN)
        pid = (await first.create_session(_config("s1", SLEEPER))).pid
        assert pid is not None
        await first.shutdown()

        second = _agent(replace(runtime, release=taken_over_by), _SECOND_TOKEN)
        try:
            taken = await second.adopt_held_sessions()

            assert taken == (frozenset({"s1"}) if adopted else frozenset())
            assert [info.session_id for info in second.list_sessions()] == sorted(taken)
            assert pid_alive(pid)
            if not adopted:
                # It waits for the next start of the agent that keeps it.
                assert holder_hello(runtime.socket_path("s1"))["exit_status"] is None
        finally:
            await second.stop_all()


def _socket_of_a_holder(
    runtime: HolderRuntime, name: str, holder_pid: int, *, listens: bool,
) -> tuple[Path, socket.socket]:
    """A holder's socket and record made by the test. A socket that does not
    listen refuses every connection."""
    path = runtime.socket_dir / f"{name}{wire.SOCKET_SUFFIX}"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    if listens:
        sock.listen(1)
    else:
        sock.close()
    write_holder_record(path, holder_pid)
    return path, sock


def _stored(**overrides: object) -> dict[str, object]:
    meta: dict[str, object] = {
        "session_id": "s1",
        "command": ["codex", "--yolo"],
        "kind": "codex",
        "created_at": "2026-11-29T10:00:00+00:00",
    }
    meta.update(overrides)
    return meta


class TestStoredMetadata:
    """The holder returns what an earlier agent release stored in it."""

    @pytest.mark.parametrize(
        "broken",
        [
            {"session_id": "another-session"},
            {"command": "codex --yolo"},
            {"command": ["codex", 7]},
            {"kind": 7},
            {"created_at": "yesterday"},
        ],
        ids=["other_session", "command_string", "command_item", "kind", "created_at"],
    )
    def test_metadata_that_cannot_describe_the_session_is_refused(
        self, broken: dict[str, object],
    ) -> None:
        with pytest.raises((KeyError, TypeError, ValueError)):
            _restore_session(_stored(**broken), "s1")

    def test_metadata_without_a_command_is_refused(self) -> None:
        meta = _stored()
        del meta["command"]

        with pytest.raises((KeyError, TypeError, ValueError)):
            _restore_session(meta, "s1")
