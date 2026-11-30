"""Builds the Mobaide secure channel test vectors.

The vectors live in ``tests/protocol_fixtures/secure_channel/`` and are shared
by the agent, Android, iOS and web. Every key here is derived from a fixed
label, exists only for tests, and protects nothing.

Run ``python -m tests.secure_channel_vectors`` from ``mobaide_agent/`` to write
the files again after a contract change. ``noise_ik_public.json`` holds
published Noise vectors and is not built here.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from mobaide.secure_channel.channel import (
    CHANNEL_LABEL,
    CHANNEL_VERSION,
    MAX_FRAGMENT_BODY_LEN,
    MAX_MESSAGE_LEN,
    MAX_RECORD_LEN,
    AgentHandshake,
    DeviceHandshake,
    DeviceHello,
    Purpose,
    build_prologue,
    clean_device_name,
    fragment_message,
)
from mobaide.secure_channel.noise import (
    CipherState,
    InitiatorHandshake,
    KeyPair,
    ResponderHandshake,
)

FIXTURE_DIR = (
    Path(__file__).resolve().parents[2] / "tests" / "protocol_fixtures" / "secure_channel"
)

TEST_ONLY = (
    "TEST-ONLY. Every key and secret in this file is derived from a fixed label "
    "and protects nothing. Never use one outside tests."
)

HANDSHAKE_DESCRIPTION = (
    "Mobaide secure channel handshake vectors (PROTOCOL.md, proto-v8). "
    "prologues: build each prologue from purpose, agent_id and session_id. "
    "handshakes: the device uses keys.device_static_* and keys.device_ephemeral_*, "
    "the agent keys.agent_static_* and keys.agent_ephemeral_*; device_hello gives "
    "message_1_hex, the agent answers message_2_hex, both sides get "
    "handshake_hash_hex; records lists the records in order: the side in 'from' "
    "seals message_hex into the one record record_hex, or, with 'ping': true, makes "
    "a ping, which carries 'count' (the records that side received so far) and has "
    "no message. rejected_message_1: the agent "
    "must refuse message_1_hex for the given purpose, agent_id and session_id "
    "(agent side only). rejected_message_2: a device that sent message 1 of the "
    "handshake named by rejected_message_2_handshake must refuse message_2_hex; "
    "agent_static_public_hex, when present, is the agent key that the device "
    "pinned instead of keys.agent_static_public_hex. device_names: a client turns "
    "the text 'raw' into the device name 'clean' before it sends a hello."
)

RECORDS_DESCRIPTION = (
    "Mobaide secure channel record vectors (PROTOCOL.md, proto-v8). key_hex is "
    "the AES-256-GCM key of both ciphers of every channel here; each cipher "
    "starts at nonce 0. stream: one channel seals these entries in order; an "
    "entry is a message (message_hex, or message_len bytes of message_pattern "
    "index_mod_251, where byte i has the value i % 251) or a ping ('ping': true; "
    "the sealing channel received nothing, so its count is 0); "
    "records lists its records with kind (final, more or ping), body_len and "
    "record_hex or record_sha256_hex; a second channel opens the same records in "
    "order and gets each message back, and nothing for a ping. rejected_records: "
    "a new channel (with max_message_len when given) opens 'records' in order; an "
    "entry is {'hex'}, {'blob': name} for blobs[name + '_hex'], or "
    "{'zero_bytes': n}; the first accepted_records records open, the next one "
    "must be refused, later ones are not fed, and the channel then refuses "
    "every call."
)

LOW_ORDER_POINT = bytes.fromhex(
    "e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800"
)

AGENT_ID = "agent-test-0001"
SESSION_ID = "session-test-0001"
DEVICE_ID = "00000000-0000-4000-8000-000000000001"
PATTERN = "index_mod_251"
KIND_FINAL, KIND_MORE, KIND_PING = 0x00, 0x01, 0x02
KIND_NAMES = {KIND_FINAL: "final", KIND_MORE: "more", KIND_PING: "ping"}
NO_RECORDS = bytes(8)


def _secret(label: str) -> bytes:
    return hashlib.sha256(f"mobaide secure channel test vector: {label}".encode()).digest()


def _key(label: str) -> KeyPair:
    return KeyPair.from_private_key(_secret(label))


DEVICE_STATIC = _key("device static")
DEVICE_EPHEMERAL = _key("device ephemeral")
AGENT_STATIC = _key("agent static")
AGENT_EPHEMERAL = _key("agent ephemeral")
OTHER_AGENT_STATIC = _key("other agent static")
RECORD_KEY = _secret("record key")
OTHER_RECORD_KEY = _secret("other record key")


def pattern_bytes(length: int) -> bytes:
    """The ``index_mod_251`` pattern: byte ``i`` has the value ``i % 251``."""
    return bytes(i % 251 for i in range(length))


def _json_bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def _prologue_case(name: str, purpose: Purpose, agent_id: str, session_id: str) -> dict:
    return {
        "name": name,
        "purpose": int(purpose),
        "agent_id": agent_id,
        "session_id": session_id,
        "prologue_hex": build_prologue(purpose, agent_id, session_id).hex(),
    }


PING = None


def _handshake_case(
    name: str,
    purpose: Purpose,
    session_id: str,
    hello: DeviceHello,
    messages: list[tuple[str, bytes | None]],
) -> dict:
    prologue = build_prologue(purpose, AGENT_ID, session_id)
    device = DeviceHandshake(
        device_key=DEVICE_STATIC,
        agent_public_key=AGENT_STATIC.public_key,
        prologue=prologue,
        ephemeral=DEVICE_EPHEMERAL,
    )
    agent = AgentHandshake(
        agent_key=AGENT_STATIC, prologue=prologue, ephemeral=AGENT_EPHEMERAL
    )
    message_1 = device.start(hello)
    device_public_key, seen_hello = agent.receive(message_1)
    assert device_public_key == DEVICE_STATIC.public_key and seen_hello == hello
    message_2, agent_channel = agent.respond()
    device_channel = device.finish(message_2)
    records = []
    received = {"device": 0, "agent": 0}
    for sender, message in messages:
        source, sink = (
            (device_channel, agent_channel)
            if sender == "device"
            else (agent_channel, device_channel)
        )
        if message is None:
            record = source.ping()
            assert sink.open(record) is None
            assert sink.records_acked == received[sender]
            records.append(
                {
                    "from": sender,
                    "ping": True,
                    "count": received[sender],
                    "record_hex": record.hex(),
                }
            )
        else:
            sealed = source.seal(message)
            assert len(sealed) == 1
            assert sink.open(sealed[0]) == message
            records.append(
                {"from": sender, "message_hex": message.hex(), "record_hex": sealed[0].hex()}
            )
        received["agent" if sender == "device" else "device"] += 1
    return {
        "name": name,
        "purpose": int(purpose),
        "agent_id": AGENT_ID,
        "session_id": session_id,
        "prologue_hex": prologue.hex(),
        "device_hello": {"name": hello.name, "platform": hello.platform},
        "device_hello_hex": hello.encode().hex(),
        "message_1_hex": message_1.hex(),
        "message_2_hex": message_2.hex(),
        "handshake_hash_hex": device_channel.handshake_hash.hex(),
        "records": records,
    }


def _raw_message_1(
    *,
    prologue: bytes,
    payload: bytes,
    agent_public_key: bytes = AGENT_STATIC.public_key,
    device_key: KeyPair = DEVICE_STATIC,
) -> bytes:
    return InitiatorHandshake(
        static=device_key,
        remote_static=agent_public_key,
        prologue=prologue,
        ephemeral=DEVICE_EPHEMERAL,
    ).write_message_1(payload)


def _flip(data: bytes, index: int) -> bytes:
    changed = bytearray(data)
    changed[index] ^= 0x01
    return bytes(changed)


def build_handshake_vectors() -> dict:
    android = DeviceHello(name="Pixel 9", platform="android")
    pairing_secret = _secret("pairing secret").hex()
    handshakes = [
        _handshake_case(
            "requests_at_pairing",
            Purpose.REQUESTS,
            "",
            android,
            [
                ("device", _json_bytes({"device_id": DEVICE_ID, "pairing_secret": pairing_secret})),
                ("agent", _json_bytes({"ok": True})),
                (
                    "device",
                    _json_bytes(
                        {
                            "request_id": "5f2a8c1e9b7d4a36b0c4d2e8f1a35c79",
                            "method": "GET",
                            "path": "/api/sessions",
                        }
                    ),
                ),
                (
                    "agent",
                    _json_bytes(
                        {
                            "request_id": "5f2a8c1e9b7d4a36b0c4d2e8f1a35c79",
                            "status": 200,
                            "body": {"sessions": []},
                        }
                    ),
                ),
            ],
        ),
        _handshake_case(
            "session_io",
            Purpose.SESSION_IO,
            SESSION_ID,
            DeviceHello(name="iPhone 17", platform="ios"),
            [
                ("device", _json_bytes({"device_id": DEVICE_ID})),
                ("agent", _json_bytes({"ok": True})),
                ("agent", bytes.fromhex("00ff10") + b"binary frame from the agent"),
                ("device", bytes.fromhex("01") + b"binary frame from the device"),
                ("agent", PING),
                ("device", PING),
                ("agent", b""),
                ("device", PING),
            ],
        ),
        _handshake_case(
            "hello_name_at_the_limit",
            Purpose.SESSIONS_LIST,
            "",
            DeviceHello(name="\U0001f600" * 100, platform="android"),
            [
                ("device", _json_bytes({"device_id": DEVICE_ID})),
                ("agent", _json_bytes({"ok": True})),
            ],
        ),
        _handshake_case(
            "events_device_not_enrolled",
            Purpose.EVENTS,
            "",
            DeviceHello(name="Firefox — Büro", platform="web"),
            [
                ("device", _json_bytes({"device_id": DEVICE_ID})),
                ("agent", _json_bytes({"ok": False, "error": "device_not_enrolled"})),
            ],
        ),
    ]

    requests = build_prologue(Purpose.REQUESTS, AGENT_ID)
    session = build_prologue(Purpose.SESSION_IO, AGENT_ID, SESSION_ID)
    good = _raw_message_1(prologue=session, payload=android.encode())
    next_version = bytearray(session)
    next_version[len(CHANNEL_LABEL)] = CHANNEL_VERSION + 1

    def rejected_1(name: str, message: bytes, **extra: Any) -> dict:
        case = {
            "name": name,
            "purpose": int(Purpose.SESSION_IO),
            "agent_id": AGENT_ID,
            "session_id": SESSION_ID,
            "message_1_hex": message.hex(),
        }
        case.update(extra)
        return case

    def hello_case(name: str, payload: bytes) -> dict:
        return rejected_1(name, _raw_message_1(prologue=session, payload=payload))

    rejected_message_1 = [
        rejected_1(
            "made_for_another_agent_key",
            _raw_message_1(
                prologue=session,
                payload=android.encode(),
                agent_public_key=OTHER_AGENT_STATIC.public_key,
            ),
        ),
        rejected_1(
            "made_for_another_session",
            _raw_message_1(
                prologue=build_prologue(Purpose.SESSION_IO, AGENT_ID, "session-test-0002"),
                payload=android.encode(),
            ),
        ),
        rejected_1(
            "made_for_another_purpose",
            _raw_message_1(prologue=requests, payload=android.encode()),
        ),
        rejected_1(
            "made_for_another_agent_id",
            _raw_message_1(
                prologue=build_prologue(Purpose.SESSION_IO, "agent-test-0002", SESSION_ID),
                payload=android.encode(),
            ),
        ),
        rejected_1(
            "made_for_another_channel_version",
            _raw_message_1(prologue=bytes(next_version), payload=android.encode()),
        ),
        rejected_1("changed_device_key_byte", _flip(good, 40)),
        rejected_1("changed_last_byte", _flip(good, len(good) - 1)),
        rejected_1("too_short", good[:95]),
        rejected_1("all_zero_ephemeral_key", bytes(32) + good[32:]),
        hello_case("hello_is_not_json", b"not json"),
        hello_case("hello_is_not_an_object", b'["Pixel 9","android"]'),
        hello_case("hello_has_an_unknown_platform", _json_bytes({"name": "X", "platform": "desktop"})),
        hello_case("hello_has_no_name", _json_bytes({"platform": "android"})),
        hello_case("hello_name_is_too_long", _json_bytes({"name": "n" * 101, "platform": "android"})),
        hello_case(
            "hello_is_too_long",
            _json_bytes({"name": "n", "platform": "android", "padding": "p" * 1024}),
        ),
    ]

    rejected_message_1 += [
        hello_case(
            "hello_name_has_a_control_character",
            _json_bytes({"name": "Pixel\x1b[2J", "platform": "android"}),
        ),
        hello_case(
            "hello_name_has_a_format_character",
            _json_bytes({"name": "Pixel\u202e9", "platform": "android"}),
        ),
        hello_case(
            "hello_name_has_a_lone_surrogate",
            b'{"name":"\\ud83d","platform":"web"}',
        ),
        hello_case(
            "hello_name_has_101_code_points",
            json.dumps(
                {"name": "\U0001f600" * 101, "platform": "android"},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8"),
        ),
        rejected_1(
            "device_key_is_a_low_order_point",
            _raw_message_1(
                prologue=session,
                payload=android.encode(),
                device_key=KeyPair(DEVICE_STATIC.private_key, LOW_ORDER_POINT),
            ),
        ),
    ]

    base = handshakes[1]
    good_2 = bytes.fromhex(base["message_2_hex"])

    def responder_after_message_1() -> ResponderHandshake:
        responder = ResponderHandshake(
            static=AGENT_STATIC, prologue=session, ephemeral=AGENT_EPHEMERAL
        )
        responder.read_message_1(bytes.fromhex(base["message_1_hex"]))
        return responder

    rejected_message_2 = [
        {"name": "changed_first_byte", "message_2_hex": _flip(good_2, 0).hex()},
        {"name": "changed_last_byte", "message_2_hex": _flip(good_2, len(good_2) - 1).hex()},
        {"name": "too_short", "message_2_hex": good_2[:47].hex()},
        {"name": "all_zero_ephemeral_key", "message_2_hex": (bytes(32) + good_2[32:]).hex()},
        {
            "name": "carries_a_payload",
            "message_2_hex": responder_after_message_1().write_message_2(b"x").hex(),
        },
        {
            "name": "device_pinned_another_agent_key",
            "agent_static_public_hex": OTHER_AGENT_STATIC.public_key.hex(),
            "message_2_hex": good_2.hex(),
        },
    ]

    device_names = [
        {"name": "plain", "raw": "Pixel 9"},
        {"name": "spaces_at_the_ends", "raw": "  Pixel 9  "},
        {"name": "control_characters", "raw": "Pixel\x1b[2J\r\n9\x00"},
        {"name": "format_characters", "raw": "Pi\u202exel\u200b 9\ufeff"},
        {"name": "line_separators", "raw": "Pixel\u2028 9\u2029"},
        {"name": "non_ascii_stays", "raw": "Büro — Firefox"},
        {"name": "cut_at_100_code_points", "raw": "\U0001f600" * 120},
        {"name": "space_left_at_the_cut", "raw": "a" * 99 + " b"},
        {"name": "nothing_left", "raw": " \x07\u200b "},
        {"name": "empty", "raw": ""},
    ]
    for case in device_names:
        case["clean"] = clean_device_name(case["raw"])

    return {
        "test_only": TEST_ONLY,
        "description": HANDSHAKE_DESCRIPTION,
        "channel_label": CHANNEL_LABEL.decode("ascii"),
        "channel_version": CHANNEL_VERSION,
        "keys": {
            "device_static_private_hex": DEVICE_STATIC.private_key.hex(),
            "device_static_public_hex": DEVICE_STATIC.public_key.hex(),
            "device_ephemeral_private_hex": DEVICE_EPHEMERAL.private_key.hex(),
            "device_ephemeral_public_hex": DEVICE_EPHEMERAL.public_key.hex(),
            "agent_static_private_hex": AGENT_STATIC.private_key.hex(),
            "agent_static_public_hex": AGENT_STATIC.public_key.hex(),
            "agent_ephemeral_private_hex": AGENT_EPHEMERAL.private_key.hex(),
            "agent_ephemeral_public_hex": AGENT_EPHEMERAL.public_key.hex(),
        },
        "prologues": [
            _prologue_case("session_io", Purpose.SESSION_IO, AGENT_ID, SESSION_ID),
            _prologue_case("sessions_list", Purpose.SESSIONS_LIST, AGENT_ID, ""),
            _prologue_case("events", Purpose.EVENTS, AGENT_ID, ""),
            _prologue_case("autoscan", Purpose.AUTOSCAN, AGENT_ID, ""),
            _prologue_case("requests", Purpose.REQUESTS, AGENT_ID, ""),
            _prologue_case("non_ascii_ids", Purpose.SESSION_IO, "agent-é", "sitzung-ü-1"),
            _prologue_case("agent_id_of_128_bytes", Purpose.EVENTS, "a" * 128, ""),
            _prologue_case("ids_of_255_bytes", Purpose.SESSION_IO, "a" * 255, "s" * 255),
        ],
        "handshakes": handshakes,
        "rejected_message_1": rejected_message_1,
        "rejected_message_2_handshake": base["name"],
        "rejected_message_2": rejected_message_2,
        "device_names": device_names,
    }


def build_record_vectors() -> dict:
    stream_cipher = CipherState(RECORD_KEY)
    stream = []
    for name, message, literal in (
        ("empty", b"", True),
        ("one_byte", b"\x7f", True),
        ("text", b'{"type":"sessions.changed"}', True),
        ("ping", None, True),
        ("one_full_record", pattern_bytes(MAX_FRAGMENT_BODY_LEN), False),
        ("one_byte_over_a_record", pattern_bytes(MAX_FRAGMENT_BODY_LEN + 1), False),
        ("two_full_records", pattern_bytes(2 * MAX_FRAGMENT_BODY_LEN), False),
        ("four_records", pattern_bytes(200_000), False),
        ("short_after_long", b"ok", True),
    ):
        fragments = [bytes([KIND_PING]) + NO_RECORDS] if message is None else fragment_message(message)
        records = []
        for fragment in fragments:
            record = stream_cipher.encrypt(b"", fragment)
            entry: dict[str, Any] = {
                "kind": KIND_NAMES[fragment[0]],
                "body_len": len(fragment) - 1,
            }
            if literal:
                entry["record_hex"] = record.hex()
            else:
                entry["record_sha256_hex"] = hashlib.sha256(record).hexdigest()
            records.append(entry)
        case: dict[str, Any] = {"name": name}
        if message is None:
            case["ping"] = True
        elif literal:
            case["message_hex"] = message.hex()
        else:
            case["message_pattern"] = PATTERN
            case["message_len"] = len(message)
        case["records"] = records
        stream.append(case)

    def sealed(*plaintexts: tuple[int, bytes], key: bytes = RECORD_KEY) -> list[bytes]:
        cipher = CipherState(key)
        return [cipher.encrypt(b"", bytes([kind]) + body) for kind, body in plaintexts]

    def count(records: int) -> bytes:
        return records.to_bytes(8, "big")

    final, more, ping = KIND_FINAL, KIND_MORE, KIND_PING
    full = pattern_bytes(MAX_FRAGMENT_BODY_LEN)
    first, second, third = sealed((final, b"first"), (final, b"second"), (final, b"third"))
    full_more_at_0 = sealed((more, full))[0]
    _, full_more_at_1, empty_final = sealed((final, b"first"), (more, full), (final, b""))
    over_limit_final = sealed((final, b"first"), (more, full), (final, pattern_bytes(4_483)))[2]

    def rejected(name: str, records: list[Any], accepted: int, **extra: Any) -> dict:
        case: dict[str, Any] = {"name": name}
        case.update(extra)
        case["records"] = [
            entry if isinstance(entry, dict) else {"hex": entry.hex()} for entry in records
        ]
        case["accepted_records"] = accepted
        return case

    blob_at_0 = {"blob": "full_more_record_at_nonce_0"}
    blob_at_1 = {"blob": "full_more_record_at_nonce_1"}
    rejected_records = [
        rejected("changed_byte", [_flip(first, 2)], 0),
        rejected("changed_tag", [_flip(first, len(first) - 1)], 0),
        rejected("replayed", [first, first], 1),
        rejected("out_of_order", [second, first], 0),
        rejected("dropped_record", [first, third], 1),
        rejected("wrong_key", sealed((final, b"first"), key=OTHER_RECORD_KEY), 0),
        rejected("no_kind_byte", [CipherState(RECORD_KEY).encrypt(b"", b"")], 0),
        rejected("shorter_than_a_tag", [first[:15]], 0),
        rejected("unknown_kind", [first, sealed((final, b"first"), (3, b"x"))[1]], 1),
        rejected("more_fragment_is_not_full", [first, sealed((final, b"first"), (more, b"short"))[1]], 1),
        rejected("empty_final_after_more", [first, blob_at_1, empty_final], 2),
        rejected(
            "message_over_the_limit",
            [first, blob_at_1, over_limit_final],
            2,
            max_message_len=70_000,
        ),
        rejected("record_over_the_limit", [{"zero_bytes": MAX_RECORD_LEN + 1}], 0),
        rejected("first_record_is_a_more_record", [blob_at_0], 0),
        rejected("first_record_is_a_ping", sealed((ping, count(0))), 0),
        rejected("ping_has_no_count", [first, sealed((final, b"first"), (ping, b""))[1]], 1),
        rejected(
            "ping_count_is_too_long",
            [first, sealed((final, b"first"), (ping, count(0) + b"\x00"))[1]],
            1,
        ),
        rejected(
            "ping_counts_a_record_that_was_not_sent",
            [first, sealed((final, b"first"), (ping, count(1)))[1]],
            1,
        ),
    ]

    return {
        "test_only": TEST_ONLY,
        "description": RECORDS_DESCRIPTION,
        "limits": {
            "max_record_len": MAX_RECORD_LEN,
            "max_fragment_body_len": MAX_FRAGMENT_BODY_LEN,
            "max_message_len": MAX_MESSAGE_LEN,
        },
        "key_hex": RECORD_KEY.hex(),
        "stream": stream,
        "rejected_records": rejected_records,
        "blobs": {
            "full_more_record_at_nonce_0_hex": full_more_at_0.hex(),
            "full_more_record_at_nonce_1_hex": full_more_at_1.hex(),
        },
    }


def build_vectors() -> dict[str, dict]:
    return {
        "handshake.json": build_handshake_vectors(),
        "records.json": build_record_vectors(),
    }


def render(vectors: dict) -> str:
    return json.dumps(vectors, indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    for name, vectors in build_vectors().items():
        (FIXTURE_DIR / name).write_text(render(vectors), encoding="utf-8")


if __name__ == "__main__":
    main()
