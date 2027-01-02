"""Preview grants (PROTOCOL.md "Dev-server preview"): which ports a grant may
open, when grants close, and the candidates of a session."""
from __future__ import annotations

import asyncio
import re
import socket
import subprocess
import sys
import textwrap

import pytest

from mobaide.preview import service as preview_service
from mobaide.preview.candidates import listening_ports
from mobaide.preview.service import (
    GRANT_IDLE_SECONDS,
    GRANT_MAX_SECONDS,
    MAX_GRANTS,
    PreviewError,
    PreviewService,
)

AGENT_PORT = 8765


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Flags:
    def __init__(self) -> None:
        self.strict = False
        # The keys on the device list.
        self.devices: set[str] = set()
        self.browsers_refused = False
        # The stored "Allow previews" choice of each mode.
        self.allowed = True
        self.allowed_strict = False


def _ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def _listen(host: str = "127.0.0.1") -> asyncio.Server:
    async def accept(reader, writer):
        writer.close()

    return await asyncio.start_server(accept, host, 0)


def _port(server: asyncio.Server) -> int:
    return server.sockets[0].getsockname()[1]


@pytest.fixture
async def servers():
    started: list[asyncio.Server] = []

    async def listen(host: str = "127.0.0.1") -> int:
        server = await _listen(host)
        started.append(server)
        return _port(server)

    yield listen
    for server in started:
        server.close()
        await server.wait_closed()


@pytest.fixture
def flags() -> _Flags:
    return _Flags()


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
async def previews(flags, clock):
    events: list[tuple[str, dict]] = []
    service = PreviewService(
        agent_port=AGENT_PORT,
        allowed=lambda strict: flags.allowed_strict if strict else flags.allowed,
        strict_mode=lambda: flags.strict,
        enrolled_devices=lambda: flags.devices,
        browsers_refused=lambda: flags.browsers_refused,
        publish=lambda kind, payload: events.append((kind, payload)),
        clock=clock,
        wall=lambda: clock.now + 1_700_000_000,
    )
    service.set_relay_supported(True, strict=True)
    service.events = events
    yield service
    await service.shutdown()


class TestCreate:
    async def test_a_grant_keeps_the_address_that_answered_and_gets_fresh_ids(self, previews, servers):
        port = await servers()

        first, created = await previews.create(port, "s1")
        again, created_again = await previews.create(port, None)

        assert created and not created_again
        assert again == first
        assert previews.grant(first.id).address == "127.0.0.1"
        assert re.fullmatch(r"[A-Za-z0-9_-]{22}", first.id)
        assert first.last_used_at is None
        [announced] = previews.relay_grants()
        assert announced["grant_id"] == first.id and announced["port"] == port
        assert re.fullmatch(r"[a-z2-7]{26}", announced["label"])

        await previews.delete(first.id)
        second, _ = await previews.create(port, "s1")

        assert second.id != first.id
        assert previews.relay_grants()[0]["label"] != announced["label"]

    @pytest.mark.skipif(not _ipv6_loopback(), reason="no IPv6 loopback on this host")
    async def test_a_dev_server_on_ipv6_loopback_only_gets_a_grant_on_that_address(self, previews, servers):
        port = await servers("::1")

        grant, _ = await previews.create(port, None)

        assert previews.grant(grant.id).address == "::1"

    @pytest.mark.skipif(not _ipv6_loopback(), reason="no IPv6 loopback on this host")
    async def test_two_programs_on_one_port_open_the_one_of_the_session(self, previews, monkeypatch):
        """On Windows, WSL forwards its dev server to 127.0.0.1, next to a dev
        server of Windows on ::1."""
        async def accept(reader, writer):
            writer.close()

        async def session_pid(session_id: str) -> int:
            return {"wsl": 1, "windows": 2, "other": 3}[session_id]

        own = {1: "127.0.0.1", 2: "::1"}
        monkeypatch.setattr(preview_service, "loopback_address", lambda pid, port: own.get(pid))
        previews._session_pid = session_pid
        async with await asyncio.start_server(accept, "127.0.0.1", 0) as forwarded:
            port = _port(forwarded)
            async with await asyncio.start_server(accept, "::1", port):
                windows, _ = await previews.create(port, "windows")
                assert previews.grant(windows.id).address == "::1"
                # A session without a listener there keeps the open preview.
                assert await previews.create(port, "other") == (windows, False)

                wsl, created = await previews.create(port, "wsl")

                assert created and previews.grant(wsl.id).address == "127.0.0.1"
                # A new grant, so a new origin: the two apps share no storage.
                assert [grant.id for grant in previews.public_grants()] == [wsl.id]

    @pytest.mark.parametrize(
        ("port", "status", "code"),
        [
            (1023, 422, "port_out_of_range"),
            (0, 422, "port_out_of_range"),
            (65536, 422, "port_out_of_range"),
            (AGENT_PORT, 409, "port_is_agent"),
        ],
    )
    async def test_a_port_that_is_never_a_dev_server_is_refused(self, previews, port, status, code):
        with pytest.raises(PreviewError) as refused:
            await previews.create(port, None)

        assert (refused.value.status, refused.value.code) == (status, code)
        assert previews.public_grants() == []

    async def test_the_agent_port_is_refused_even_when_it_listens(self, servers):
        port = await servers()
        service = PreviewService(agent_port=port)
        service.set_relay_supported(True)

        with pytest.raises(PreviewError) as refused:
            await service.create(port, None)

        assert refused.value.code == "port_is_agent"

    async def test_a_port_without_a_listener_is_refused(self, previews):
        with pytest.raises(PreviewError) as refused:
            await previews.create(_free_port(), None)

        assert (refused.value.status, refused.value.code) == (409, "no_listener")

    async def test_a_ninth_grant_is_refused(self, previews, servers):
        for _ in range(MAX_GRANTS):
            await previews.create(await servers(), None)

        with pytest.raises(PreviewError) as refused:
            await previews.create(await servers(), None)

        assert (refused.value.status, refused.value.code) == (409, "too_many_grants")
        assert len(previews.public_grants()) == MAX_GRANTS

    @pytest.mark.parametrize(
        ("setup", "status", "code"),
        [
            (lambda s, f: setattr(f, "strict", True), 403, "strict_mode"),
            (lambda s, f: setattr(f, "allowed", False), 403, "previews_off"),
            (lambda s, f: s.set_relay_supported(False), 409, "relay_unsupported"),
        ],
        ids=["strict", "switch off", "relay without previews"],
    )
    async def test_previews_that_are_off_refuse_a_grant(self, previews, flags, servers, setup, status, code):
        setup(previews, flags)

        with pytest.raises(PreviewError) as refused:
            await previews.create(await servers(), None)

        assert (refused.value.status, refused.value.code) == (status, code)

    @pytest.mark.parametrize(
        ("consent", "relay", "relay_strict", "reason"),
        [
            (False, True, True, "strict_mode"),
            (False, False, False, "strict_mode"),
            (True, True, True, None),
            (True, True, False, "strict_mode"),
            (True, False, False, "relay_unsupported"),
        ],
        ids=[
            "no consent", "no consent, relay without previews", "consent",
            "consent, relay that refuses a strict agent", "consent, relay without previews",
        ],
    )
    async def test_a_strict_agent_opens_a_grant_only_with_the_consent_and_a_relay_that_takes_it(
        self, previews, flags, servers, consent, relay, relay_strict, reason
    ):
        port = await servers()
        flags.strict = True
        # The switch of compatible mode is on, and never counts as the consent.
        assert flags.allowed is True
        flags.allowed_strict = consent
        previews.set_relay_supported(relay, strict=relay_strict)

        if reason is None:
            await previews.create(port, None)
        else:
            with pytest.raises(PreviewError) as refused:
                await previews.create(port, None)
            assert refused.value.code == reason

        assert previews.reason() == reason
        assert [grant.port for grant in previews.public_grants()] == ([port] if reason is None else [])

    async def test_a_mode_that_cannot_be_read_counts_as_strict(self, servers):
        def broken() -> bool:
            raise OSError("settings file unreadable")

        service = PreviewService(agent_port=AGENT_PORT, strict_mode=broken)
        service.set_relay_supported(True)

        with pytest.raises(PreviewError) as refused:
            await service.create(await servers(), None)

        assert refused.value.code == "strict_mode"


class TestClose:
    @pytest.mark.parametrize(
        ("turn_off", "reason"),
        [
            (lambda s, f: setattr(f, "strict", True), "strict_mode"),
            (lambda s, f: setattr(f, "allowed", False), "previews_off"),
            (lambda s, f: s.set_relay_supported(False), "relay_unsupported"),
        ],
        ids=["strict", "switch off", "relay without previews"],
    )
    async def test_previews_turning_off_close_every_grant_and_announce_it(
        self, previews, flags, servers, turn_off, reason
    ):
        await previews.create(await servers(), None)
        await previews.create(await servers(), None)
        previews.events.clear()

        turn_off(previews, flags)
        previews.settle()

        assert previews.public_grants() == []
        assert previews.events == [
            ("previews.changed", {"enabled": False, "reason": reason, "grants": []}),
        ]

    async def test_a_device_that_leaves_the_list_closes_every_grant(self, previews, flags, servers):
        """The relay lets each signed-in device into each open grant, so the
        agent cannot know which one the removed device still uses."""
        flags.devices = {"phone"}
        older, _ = await previews.create(await servers(), None)
        flags.devices = {"phone", "tablet"}
        previews.sweep()
        newer, _ = await previews.create(await servers(), None)
        previews.sweep()
        assert [grant.id for grant in previews.public_grants()] == [older.id, newer.id]
        previews.events.clear()

        flags.devices = {"phone"}
        previews.sweep()

        assert previews.public_grants() == []
        assert previews.events == [
            ("previews.changed", {"enabled": True, "reason": None, "grants": []}),
        ]
        # The devices that stay can open it again.
        _, created = await previews.create(await servers(), None)
        previews.sweep()
        assert created and len(previews.public_grants()) == 1

    async def test_a_device_removed_while_its_grant_opens_does_not_keep_it(
        self, previews, flags, servers
    ):
        flags.devices = {"phone", "tablet"}

        async def session_pid(session_id: str) -> None:
            flags.devices = {"phone"}

        previews._session_pid = session_pid
        await previews.create(await servers(), "s1")
        previews.sweep()

        assert previews.public_grants() == []

    async def test_refusing_browsers_closes_every_grant_that_a_browser_could_open(
        self, previews, flags, servers
    ):
        flags.devices = {"phone"}
        flags.browsers_refused = True
        await previews.create(await servers(), None)
        previews.sweep()
        assert len(previews.public_grants()) == 1

        # Browsers that are allowed later can open the older grant too.
        flags.browsers_refused = False
        previews.sweep()
        assert len(previews.public_grants()) == 1
        previews.events.clear()

        flags.browsers_refused = True
        previews.sweep()

        assert previews.public_grants() == []
        assert previews.events == [
            ("previews.changed", {"enabled": True, "reason": None, "grants": []}),
        ]

    async def test_browsers_refused_while_a_grant_opens_do_not_keep_it(
        self, previews, flags, servers
    ):
        async def session_pid(session_id: str) -> None:
            flags.browsers_refused = True

        previews._session_pid = session_pid
        await previews.create(await servers(), "s1")
        previews.sweep()

        assert previews.public_grants() == []

    async def test_a_device_list_that_turns_unreadable_closes_every_grant(self, previews, servers):
        await previews.create(await servers(), None)

        def broken() -> set[str]:
            raise OSError("devices file unreadable")

        previews._enrolled_devices = broken
        previews.sweep()

        assert previews.public_grants() == []

    async def test_a_grant_ends_after_two_hours_without_traffic(self, previews, servers, clock):
        grant, _ = await previews.create(await servers(), None)
        previews.events.clear()

        clock.now += GRANT_IDLE_SECONDS - 1
        previews.sweep()
        assert previews.grant(grant.id) is not None
        previews.touch(grant.id)
        clock.now += GRANT_IDLE_SECONDS - 1
        previews.sweep()
        assert previews.grant(grant.id) is not None
        assert previews.public_grants()[0].last_used_at is not None

        clock.now += 1
        previews.sweep()

        assert previews.grant(grant.id) is None
        assert previews.events == [
            ("previews.changed", {"enabled": True, "reason": None, "grants": []}),
        ]

    async def test_a_grant_ends_after_a_day_even_with_traffic(self, previews, servers, clock):
        grant, _ = await previews.create(await servers(), None)
        start = clock.now

        while clock.now < start + GRANT_MAX_SECONDS - 3600:
            clock.now += 3600
            previews.touch(grant.id)
            previews.sweep()
        assert previews.grant(grant.id) is not None

        clock.now = start + GRANT_MAX_SECONDS
        previews.sweep()

        assert previews.grant(grant.id) is None

    async def test_each_open_and_close_publishes_the_grant_list(self, previews, servers):
        previews.events.clear()

        grant, _ = await previews.create(await servers(), "s1")
        await previews.delete(grant.id)

        assert [(kind, [g["id"] for g in payload["grants"]]) for kind, payload in previews.events] == [
            ("previews.changed", [grant.id]),
            ("previews.changed", []),
        ]

    async def test_deleting_a_closed_grant_is_404(self, previews):
        with pytest.raises(PreviewError) as refused:
            await previews.delete("no-such-grant")

        assert (refused.value.status, refused.value.code) == (404, "grant_not_found")


class TestChangePath:
    def test_with_an_enrolled_device_only_the_secure_path_may_change_grants(self, previews, flags):
        previews.require_change_path(secure=False)
        flags.devices.add("phone")

        with pytest.raises(PreviewError) as refused:
            previews.require_change_path(secure=False)
        previews.require_change_path(secure=True)

        assert (refused.value.status, refused.value.code) == (403, "secure_channel_required")

    def test_a_device_list_that_cannot_be_read_counts_as_enrolled(self):
        def broken() -> set[str]:
            raise OSError("devices file unreadable")

        service = PreviewService(agent_port=AGENT_PORT, enrolled_devices=broken)

        with pytest.raises(PreviewError) as refused:
            service.require_change_path(secure=False)

        assert refused.value.code == "secure_channel_required"


class TestCandidates:
    async def test_the_scan_is_kept_two_seconds_and_a_failed_scan_lists_nothing(
        self, previews, clock, monkeypatch
    ):
        scans: list[int] = []

        def scan(pid: int, *, agent_port: int) -> list[tuple[int, str]]:
            scans.append(pid)
            if len(scans) == 2:
                raise PermissionError("access denied")
            return [(5173, "node")]

        async def session_pid(session_id: str) -> int | None:
            return 4242

        monkeypatch.setattr(preview_service, "listening_ports", scan)
        previews._session_pid = session_pid

        first = await previews.status("s1")
        clock.now += 1.9
        cached = await previews.status("s1")
        clock.now += 0.2
        failed = await previews.status("s1")

        assert [c.model_dump() for c in first.candidates] == [
            {"port": 5173, "process_name": "node", "session_id": "s1"},
        ]
        assert cached.candidates == first.candidates
        assert failed.candidates == []
        assert scans == [4242, 4242]

    async def test_previews_that_are_off_list_no_candidates(self, previews, flags, monkeypatch):
        monkeypatch.setattr(
            preview_service, "listening_ports", lambda pid, *, agent_port: [(5173, "node")]
        )

        async def session_pid(session_id: str) -> int | None:
            return 4242

        previews._session_pid = session_pid
        flags.allowed = False

        status = await previews.status("s1")

        assert (status.enabled, status.reason, status.candidates) == (False, "previews_off", [])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process tree")
def test_a_scan_lists_the_listeners_of_the_session_and_its_descendants():
    child_code = textwrap.dedent(
        """
        import socket, sys
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen()
        print(server.getsockname()[1], flush=True)
        sys.stdin.read()
        """
    )
    session_code = textwrap.dedent(
        f"""
        import socket, subprocess, sys
        wild = socket.socket()
        wild.bind(("0.0.0.0", 0))
        wild.listen()
        agent = socket.socket()
        agent.bind(("127.0.0.1", 0))
        agent.listen()
        child = subprocess.Popen([sys.executable, "-c", {child_code!r}], stdout=subprocess.PIPE)
        print(wild.getsockname()[1], agent.getsockname()[1], child.stdout.readline().decode().strip(), flush=True)
        sys.stdin.read()
        child.wait()
        """
    )
    session = subprocess.Popen(
        [sys.executable, "-c", session_code], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        wild, agent, child = (int(p) for p in session.stdout.readline().split())

        found = listening_ports(session.pid, agent_port=agent)

        assert [port for port, _ in found] == sorted([wild, child])
        assert all(name for _, name in found)
    finally:
        session.stdin.close()
        session.wait(timeout=10)
