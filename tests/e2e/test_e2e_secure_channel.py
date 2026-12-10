"""End-to-end tests of the secure channel (PROTOCOL.md, proto-v8).

The stack agent was paired by QR with a version 2 pairing code, and
``e2e_stack.device`` enrolled with it in the same scan. Every
test here drives the real relay and the real agent over real sockets; the
device side is the mock client on ``mobaide.secure_channel``.

Sessions are SHELL sessions on the agent's fake PTY, which echoes its input:
what a session's output holds is exactly what was written to its PTY.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import uuid

import pytest
import websockets

from hostile_relay import TO_AGENT, TO_DEVICE, HostileRelay
from mobaide.secure_channel.noise import KeyPair, NoiseError
from mock_mobile_client import (
    FRAME_INPUT,
    MockDevice,
    SecureChannelClosed,
    SecureOpenRefused,
)

pytestmark = pytest.mark.timeout(120)

AGENT_OFFLINE_FOR_A_MOMENT = 4012
HANDSHAKE_FAILED = 4020
RECORD_INVALID = 4021
DEVICE_NOT_ENROLLED = 4022
PAIRING_REFUSED = 4023

# Binary frame 0 of a direction is its handshake message, frame 1 the open
# request or the open result.
_FIRST_RECORD_AFTER_OPEN = 2
_SNAPSHOT_EVENTS = [
    "sessions.changed",
    "projects.changed",
    "voice.changed",
    "agent_settings.changed",
]


def _unique(prefix: str) -> bytes:
    return f"{prefix}-{uuid.uuid4().hex[:8]}".encode()


def _create_session_request() -> bytes:
    return json.dumps(
        {
            "request_id": secrets.token_hex(16),
            "method": "POST",
            "path": "/api/sessions",
            "body": {},
        }
    ).encode()


async def _session_ids(client, device, agent_id: str, token: str) -> set[str]:
    listed = await client.secure_request(device, agent_id, token, "GET", "/api/sessions")
    assert listed.status == 200, listed
    return {session["session_id"] for session in listed.body}


async def _delete_sessions(client, device, agent_id: str, token: str, session_ids) -> None:
    # Each live session holds a reader thread of the agent, and the stack
    # agent serves every test of the run: leave none behind.
    for session_id in session_ids:
        await client.secure_request(
            device, agent_id, token, "DELETE", f"/api/sessions/{session_id}"
        )


@contextlib.asynccontextmanager
async def _session(client, device, agent_id: str, token: str):
    """A SHELL session made on the request channel, deleted at the end."""
    created = await client.secure_request(
        device, agent_id, token, "POST", "/api/sessions", {}
    )
    assert created.status == 201, created
    session_id = created.body["session_id"]
    try:
        yield session_id
    finally:
        await _delete_sessions(client, device, agent_id, token, [session_id])


async def _honest_session_output(
    client, device, agent_id: str, token: str, session_id: str
) -> bytes:
    """Attach with no man-in-the-middle and return everything the PTY echoed
    so far, up to and including a fresh marker.

    The marker goes through the same input queue as every earlier frame, so
    an earlier input that reached the PTY is echoed before it.
    """
    marker = _unique("HONEST")
    async with await client.secure_connect(
        device, agent_id, "session_io", token, session_id=session_id
    ) as conn:
        replayed = await conn.read_replay()
        await conn.send(FRAME_INPUT + marker)
        return replayed + await conn.collect_output(marker)


def _flip_last_bit(frame: bytes) -> bytes:
    return frame[:-1] + bytes([frame[-1] ^ 0x01])


_ATTACKS = {
    "change": lambda frame: [_flip_last_bit(frame)],
    "replay": lambda frame: [frame, frame],
    "drop": lambda frame: [],
}


def _attack(direction: str, attack: str):
    """Tamper with the first record that follows the open record of ``direction``."""

    def tamper(frame_direction: str, index: int, frame: bytes) -> list[bytes]:
        if frame_direction == direction and index == _FIRST_RECORD_AFTER_OPEN:
            return _ATTACKS[attack](frame)
        return [frame]

    return tamper


def test_enrolled_device_works_entirely_over_the_secure_channel(e2e_stack):
    client, agent_id, device = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    token = client.mint_mobile_token(agent_id, device=device)
    marker = _unique("SECURE-PING")

    async def scenario():
        async with await client.secure_connect(
            device, agent_id, "requests", token
        ) as requests:
            created = await requests.request("POST", "/api/sessions", {})
            listed = await requests.request("GET", "/api/sessions")
            session_id = created.body["session_id"]
            (sessions,) = await client.secure_read_json(
                device, agent_id, "sessions_list", token
            )
            events = await client.secure_read_json(
                device, agent_id, "events", token, count=len(_SNAPSHOT_EVENTS)
            )
            echoed = await client.secure_drive_session(
                device,
                agent_id,
                session_id,
                token,
                frame=FRAME_INPUT + marker,
                expect=marker,
            )
            deleted = await requests.request("DELETE", f"/api/sessions/{session_id}")
        return created, listed, sessions, events, echoed, deleted

    created, listed, sessions, events, echoed, deleted = asyncio.run(scenario())

    session_id = created.body["session_id"]
    assert (created.status, listed.status, deleted.status) == (201, 200, 204)
    assert session_id in {s["session_id"] for s in listed.body}
    assert session_id in {s["session_id"] for s in sessions}
    assert [event["type"] for event in events] == _SNAPSHOT_EVENTS
    assert session_id in {s["session_id"] for s in events[0]["payload"]["sessions"]}
    assert marker in echoed


def test_unenrolled_device_keeps_plaintext_and_is_refused_on_the_secure_route(e2e_stack):
    client, agent_id = e2e_stack.client, e2e_stack.agent_id
    stranger = MockDevice(name="e2e-not-enrolled")
    # An agent public key is no secret; knowing it enrols nobody.
    stranger.pinned[agent_id] = e2e_stack.device.pinned[agent_id]
    token = client.mint_mobile_token(agent_id, device=stranger)

    def plaintext_session_ids() -> set[str]:
        resp = client.proxy_request(agent_id, token, "GET", "/api/sessions")
        resp.raise_for_status()
        return {session["session_id"] for session in resp.json()}

    session_id = client.create_shell_session(agent_id, token)
    marker = _unique("COMPAT-PING")
    echoed = asyncio.run(
        client.drive_session(
            agent_id, session_id, token, frame=FRAME_INPUT + marker, expect=marker
        )
    )
    client.proxy_request(
        agent_id, token, "DELETE", f"/api/sessions/{session_id}"
    ).raise_for_status()
    assert marker in echoed

    before = plaintext_session_ids()
    with pytest.raises(SecureOpenRefused) as refused:
        asyncio.run(
            client.secure_connect(
                stranger,
                agent_id,
                "requests",
                token,
                early_messages=(_create_session_request(),),
            )
        )

    assert refused.value.error == "device_not_enrolled"
    assert refused.value.close_code == DEVICE_NOT_ENROLLED
    # The request that rode behind the refused open request ran nothing.
    assert plaintext_session_ids() == before


def test_request_channel_runs_a_request_id_once_and_takes_no_launch_command(e2e_stack):
    client, agent_id, device = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    token = client.mint_mobile_token(agent_id, device=device)
    request_id = secrets.token_hex(16)

    async def scenario():
        before = await _session_ids(client, device, agent_id, token)
        async with await client.secure_connect(
            device, agent_id, "requests", token
        ) as conn:
            first = await conn.request(
                "POST", "/api/sessions", {}, request_id=request_id
            )
            repeat = await conn.request(
                "POST", "/api/sessions", {}, request_id=request_id
            )
        # A device repeats a request with the same ID after a reconnect.
        repeat_after_reconnect = await client.secure_request(
            device, agent_id, token, "POST", "/api/sessions", {}, request_id=request_id
        )
        # Only the relay's proxy may name a launch command, and it cannot
        # write into this channel: the agent takes none from a device.
        custom = await client.secure_request(
            device,
            agent_id,
            token,
            "POST",
            "/api/sessions",
            {
                "cli": f"custom_{secrets.token_hex(6)}",
                "resolved_command": "echo from-the-device",
                "resolved_name": "from-the-device",
            },
        )
        made = await _session_ids(client, device, agent_id, token) - before
        await _delete_sessions(client, device, agent_id, token, made)
        return first, repeat, repeat_after_reconnect, custom, made

    first, repeat, repeat_after_reconnect, custom, made = asyncio.run(scenario())

    assert first.status == 201
    for answer in (repeat, repeat_after_reconnect):
        assert (answer.status, answer.body) == (409, {"detail": "duplicate_request"})
    assert (custom.status, custom.body) == (404, {"detail": "Custom agent type not found"})
    assert made == {first.body["session_id"]}


def test_messages_longer_than_one_record_arrive_whole_in_both_directions(e2e_stack):
    client, agent_id, device = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    token = client.mint_mobile_token(agent_id, device=device)
    # Three records to the agent. Back, the replay comes in 64 KiB chunks, and
    # each chunk with its frame byte is longer than one record.
    long_input = secrets.token_hex(75_000).encode()

    async def scenario():
        async with _session(client, device, agent_id, token) as session_id:
            async with await client.secure_connect(
                device, agent_id, "session_io", token, session_id=session_id
            ) as conn:
                await conn.read_replay()
                await conn.send(FRAME_INPUT + long_input)
                live = await conn.collect_output(long_input[-64:], 30)
            async with await client.secure_connect(
                device, agent_id, "session_io", token, session_id=session_id
            ) as conn:
                return live, await conn.read_replay(30)

    live, replayed = asyncio.run(scenario())

    assert long_input in live
    assert long_input in replayed


def test_pairing_secret_enrols_one_device_and_only_on_a_requests_connection(e2e_stack):
    client, agent_id = e2e_stack.client, e2e_stack.agent_id
    agent_key = e2e_stack.device.pinned[agent_id]
    first, second = MockDevice(name="e2e-first-scan"), MockDevice(name="e2e-second-scan")
    first_token = client.mint_mobile_token(agent_id, device=first)
    second_token = client.mint_mobile_token(agent_id, device=second)

    wrong_purpose_secret = e2e_stack.enrolment_code().split("|")[6]
    with pytest.raises(SecureOpenRefused) as wrong_purpose:
        asyncio.run(
            client.secure_connect(
                first,
                agent_id,
                "events",
                first_token,
                agent_key=agent_key,
                pairing_secret=wrong_purpose_secret,
            )
        )

    code = e2e_stack.enrolment_code()
    asyncio.run(client.enrol(first, code, mobile_token=first_token))
    with pytest.raises(SecureOpenRefused) as second_use:
        asyncio.run(client.enrol(second, code, mobile_token=second_token))
    with pytest.raises(SecureOpenRefused) as not_enrolled:
        asyncio.run(
            client.secure_connect(
                second, agent_id, "requests", second_token, agent_key=agent_key
            )
        )

    for refused in (wrong_purpose.value, second_use.value):
        assert (refused.error, refused.close_code) == ("pairing_refused", PAIRING_REFUSED)
    assert agent_id not in second.pinned
    assert not_enrolled.value.error == "device_not_enrolled"


@pytest.mark.parametrize(
    ("attack", "times_written"), [("change", 0), ("replay", 1), ("drop", 0)]
)
def test_tampered_input_record_closes_the_connection_and_never_reaches_the_pty(
    e2e_stack, attack, times_written
):
    client, agent_id, device = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    token = client.mint_mobile_token(agent_id, device=device)
    attacked, following = _unique("ATTACKED"), _unique("FOLLOWING")

    async def scenario():
        async with _session(client, device, agent_id, token) as session_id:
            async with HostileRelay(
                client.ws_base, _attack(TO_AGENT, attack)
            ) as hostile:
                conn = await client.secure_connect(
                    device,
                    agent_id,
                    "session_io",
                    token,
                    session_id=session_id,
                    ws_base=hostile.ws_base,
                )
                await conn.read_replay()
                await conn.send(FRAME_INPUT + attacked)
                try:
                    await conn.send(FRAME_INPUT + following)
                except SecureChannelClosed:
                    pass
                close_code = await conn.wait_closed()
                await conn.close()
            written = await _honest_session_output(
                client, device, agent_id, token, session_id
            )
            return close_code, written

    close_code, written = asyncio.run(scenario())

    assert close_code == RECORD_INVALID
    assert written.count(attacked) == times_written
    # The agent stopped using the channel at the bad record.
    assert following not in written


@pytest.mark.parametrize("attack", ["change", "replay", "drop"])
def test_tampered_output_record_makes_the_device_drop_the_connection(e2e_stack, attack):
    client, agent_id, device = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    token = client.mint_mobile_token(agent_id, device=device)
    marker = _unique("AFTER-FAULT")

    async def scenario():
        async with _session(client, device, agent_id, token) as session_id:
            async with HostileRelay(
                client.ws_base, _attack(TO_DEVICE, attack)
            ) as hostile:
                conn = await client.secure_connect(
                    device,
                    agent_id,
                    "session_io",
                    token,
                    session_id=session_id,
                    ws_base=hostile.ws_base,
                )
                with pytest.raises(NoiseError):
                    await conn.read_replay()
                await conn.close()
            # The fault ends that connection only: a new handshake works.
            async with await client.secure_connect(
                device, agent_id, "session_io", token, session_id=session_id
            ) as conn:
                await conn.read_replay()
                await conn.send(FRAME_INPUT + marker)
                return await conn.collect_output(marker)

    assert marker in asyncio.run(scenario())


def test_replayed_connection_runs_its_request_only_once(e2e_stack):
    """A relay that kept every frame of a connection sends them again later.

    The agent answers the old handshake message, as it must, with new keys:
    the old records then fail, and nothing runs for them.
    """
    client, agent_id, device = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    token = client.mint_mobile_token(agent_id, device=device)
    kept: list[bytes] = []

    def keep(direction: str, _index: int, frame: bytes) -> list[bytes]:
        if direction == TO_AGENT:
            kept.append(frame)
        return [frame]

    async def scenario():
        before = await _session_ids(client, device, agent_id, token)
        async with HostileRelay(client.ws_base, keep) as hostile:
            async with await client.secure_connect(
                device, agent_id, "requests", token, ws_base=hostile.ws_base
            ) as conn:
                created = await conn.request("POST", "/api/sessions", {})
        async with websockets.connect(
            f"{client.ws_base}/relay/ws/secure/{agent_id}/requests?token={token}"
        ) as replay:
            for frame in kept:
                await replay.send(frame)
            try:
                while True:
                    await asyncio.wait_for(replay.recv(), 15)
            except websockets.ConnectionClosed as closed:
                close_code = closed.rcvd.code if closed.rcvd else None
        made = await _session_ids(client, device, agent_id, token) - before
        await _delete_sessions(client, device, agent_id, token, made)
        return created, close_code, made

    created, close_code, made = asyncio.run(scenario())

    # Handshake message, open request, the request.
    assert len(kept) == 3
    assert close_code == RECORD_INVALID
    assert made == {created.body["session_id"]}


def test_relay_cannot_move_a_connection_to_another_session(e2e_stack):
    client, agent_id, device = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    token = client.mint_mobile_token(agent_id, device=device)
    marker = _unique("MOVED")

    async def scenario():
        async with (
            _session(client, device, agent_id, token) as asked_for,
            _session(client, device, agent_id, token) as other,
        ):
            async with HostileRelay(
                client.ws_base, reroute=lambda path: path.replace(asked_for, other)
            ) as hostile:
                with pytest.raises(SecureChannelClosed) as closed:
                    # The session ID is part of the prologue on both sides, so
                    # the handshake fails before the device can send its input.
                    async with await client.secure_connect(
                        device,
                        agent_id,
                        "session_io",
                        token,
                        session_id=asked_for,
                        ws_base=hostile.ws_base,
                    ) as conn:
                        await conn.send(FRAME_INPUT + marker)
            written = await _honest_session_output(
                client, device, agent_id, token, other
            )
            return closed.value.code, written

    close_code, written = asyncio.run(scenario())

    assert close_code == HANDSHAKE_FAILED
    assert marker not in written


def test_device_with_a_different_agent_key_completes_no_handshake(e2e_stack):
    client, agent_id = e2e_stack.client, e2e_stack.agent_id
    newcomer = MockDevice(name="e2e-swapped-key")
    token = client.mint_mobile_token(agent_id, device=newcomer)
    code = e2e_stack.enrolment_code()
    fields = code.split("|")
    real_agent_key = bytes.fromhex(fields[5])
    fields[5] = KeyPair.generate().public_key.hex()
    swapped_code = "|".join(fields)

    with pytest.raises(SecureChannelClosed) as closed:
        asyncio.run(client.enrol(newcomer, swapped_code, mobile_token=token))
    assert closed.value.code == HANDSHAKE_FAILED
    assert agent_id not in newcomer.pinned

    # Nothing ran: the agent enrolled nobody and did not use up the secret.
    with pytest.raises(SecureOpenRefused) as refused:
        asyncio.run(
            client.secure_connect(
                newcomer, agent_id, "requests", token, agent_key=real_agent_key
            )
        )
    assert refused.value.error == "device_not_enrolled"

    asyncio.run(client.enrol(newcomer, code, mobile_token=token))
    listed = asyncio.run(
        client.secure_request(newcomer, agent_id, token, "GET", "/api/sessions")
    )
    assert listed.status == 200


def test_devices_remove_closes_open_connections_and_refuses_the_device(e2e_stack):
    client, agent_id, owner = e2e_stack.client, e2e_stack.agent_id, e2e_stack.device
    phone = MockDevice(name="e2e-removed-phone", platform="ios")
    token = client.mint_mobile_token(agent_id, device=phone)
    asyncio.run(client.enrol(phone, e2e_stack.enrolment_code(), mobile_token=token))
    owner_token = client.mint_mobile_token(agent_id, device=owner)

    async def scenario():
        async with _session(client, owner, agent_id, owner_token) as session_id:
            requests = await client.secure_connect(phone, agent_id, "requests", token)
            session = await client.secure_connect(
                phone, agent_id, "session_io", token, session_id=session_id
            )
            before = await _session_ids(client, owner, agent_id, owner_token)
            removed = await asyncio.to_thread(
                e2e_stack.agent_cli,
                e2e_stack.agent_prefix,
                "devices",
                "remove",
                phone.key.public_key.hex()[:16],
                "--yes",
            )
            assert removed.returncode == 0, removed.stderr
            # The relay still holds the connection open: a request on it must
            # find the device gone from the list.
            try:
                await requests.send(_create_session_request())
            except SecureChannelClosed:
                pass
            close_codes = await asyncio.gather(
                requests.wait_closed(10), session.wait_closed(10)
            )
            with pytest.raises(SecureOpenRefused) as refused:
                await client.secure_connect(phone, agent_id, "requests", token)
            # The other device on the list is not touched.
            after = await _session_ids(client, owner, agent_id, owner_token)
            return close_codes, refused.value, before, after

    close_codes, refused, before, after = asyncio.run(scenario())

    assert close_codes == [DEVICE_NOT_ENROLLED, DEVICE_NOT_ENROLLED]
    assert (refused.error, refused.close_code) == (
        "device_not_enrolled",
        DEVICE_NOT_ENROLLED,
    )
    assert after == before


def test_agent_restart_keeps_the_agent_key_and_the_device_list(e2e_stack, spawn_agent):
    client = e2e_stack.client
    device = MockDevice(name="e2e-restart-device", platform="web")
    agent = spawn_agent("e2e-secure-restart", claimed_by=device)
    # Without the version 2 setting an old app must still read the code.
    assert agent.pairing_code.startswith("MOBA1|")
    token = client.mint_mobile_token(agent.agent_id, device=device)
    asyncio.run(
        client.enrol(device, e2e_stack.enrolment_code(agent.prefix), mobile_token=token)
    )

    async def restart_under_an_open_connection() -> int:
        async with await client.secure_connect(
            device, agent.agent_id, "events", token
        ) as conn:
            await asyncio.to_thread(agent.restart)
            return await conn.wait_closed()

    close_code = asyncio.run(restart_under_an_open_connection())
    client.wait_agent_online(agent.agent_id)
    # The device still holds the key it pinned and enrols with nothing: the
    # handshake completes only against the same agent key, and the open
    # request is accepted only for a device on the stored list.
    listed = asyncio.run(
        client.secure_request(device, agent.agent_id, token, "GET", "/api/sessions")
    )

    assert close_code == AGENT_OFFLINE_FOR_A_MOMENT
    assert listed.status == 200
