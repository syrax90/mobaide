"""Builds the Mobaide secure channel test vectors.

The vectors live in ``tests/protocol_fixtures/secure_channel/`` and are shared
by the agent, Android, iOS and web. Every key here is derived from a fixed
label, exists only for tests, and protects nothing.

Run ``python -m tests.secure_channel_vectors`` from ``mobaide_agent/`` to write
the files again after a contract change. ``noise_ik_public.json`` holds
published Noise vectors and is not built here.
"""
from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from mobaide.secure_channel import noise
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

LOW_ORDER_KEYS_DESCRIPTION = (
    "Every X25519 public key that gives the all-zero shared secret with any "
    "private key (RFC 7748, section 6.1): the seven values below 2^255, and "
    "each of them with the highest bit set, which X25519 ignores. The keys, the "
    "purpose, the IDs and the hello are those of the handshake named by "
    "'handshake' in handshake.json. message_1_hex comes from a device with "
    "public_key_hex as its ephemeral key, and message_2_hex answers that "
    "handshake from an agent with public_key_hex as its ephemeral key. Both "
    "authenticate for a side that takes the all-zero secret, so only the check "
    "for that secret can refuse them. The agent must refuse message_1_hex. A "
    "device must refuse message_2_hex, and it must not start a handshake with "
    "public_key_hex as the pinned agent key."
)

_P = 2**255 - 19
LOW_ORDER_POINT = bytes.fromhex(
    "e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800"
)
LOW_ORDER_KEYS = {
    "zero": bytes(32),
    "one": (1).to_bytes(32, "little"),
    "order_8_first": LOW_ORDER_POINT,
    "order_8_second": bytes.fromhex(
        "5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f1157"
    ),
    "p_minus_one": (_P - 1).to_bytes(32, "little"),
    "p": _P.to_bytes(32, "little"),
    "p_plus_one": (_P + 1).to_bytes(32, "little"),
}
LOW_ORDER_KEYS |= {
    f"{name}_high_bit": key[:31] + bytes([key[31] | 0x80]) for name, key in LOW_ORDER_KEYS.items()
}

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


def _all_zero_secret_for(private_key: bytes):
    """Handshake code that computes the all-zero secret for one private key, as
    a peer computes it for a side whose public key has a low order."""
    real = noise.dh
    return patch.object(
        noise,
        "dh",
        lambda private, public: bytes(32) if private == private_key else real(private, public),
    )


def build_low_order_key_vectors() -> dict:
    handshake = next(
        case for case in build_handshake_vectors()["handshakes"] if case["name"] == "session_io"
    )
    prologue = bytes.fromhex(handshake["prologue_hex"])
    keys = []
    for name, public_key in LOW_ORDER_KEYS.items():
        with _all_zero_secret_for(DEVICE_EPHEMERAL.private_key):
            message_1 = InitiatorHandshake(
                static=DEVICE_STATIC,
                remote_static=AGENT_STATIC.public_key,
                prologue=prologue,
                ephemeral=KeyPair(DEVICE_EPHEMERAL.private_key, public_key),
            ).write_message_1(bytes.fromhex(handshake["device_hello_hex"]))
        with _all_zero_secret_for(AGENT_EPHEMERAL.private_key):
            responder = ResponderHandshake(
                static=AGENT_STATIC,
                prologue=prologue,
                ephemeral=KeyPair(AGENT_EPHEMERAL.private_key, public_key),
            )
            responder.read_message_1(bytes.fromhex(handshake["message_1_hex"]))
            message_2 = responder.write_message_2(b"")
        keys.append(
            {
                "name": name,
                "public_key_hex": public_key.hex(),
                "message_1_hex": message_1.hex(),
                "message_2_hex": message_2.hex(),
            }
        )
    return {
        "test_only": TEST_ONLY,
        "description": LOW_ORDER_KEYS_DESCRIPTION,
        "handshake": handshake["name"],
        "keys": keys,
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


DEVICE_LINK_DESCRIPTION = (
    "Mobaide device approval vectors (PROTOCOL.md, 'Secure channel device "
    "approval'). code_encode_cases: encode the fields into the MOBAE text "
    "'expect' (device_name is the name before base64url, caps the names of "
    "the ninth field). code_parse_cases: parse 'raw', a MOBAE or a MOBAD text; "
    "'expect' is the parsed fields (caps is empty for MOBAD), or null when a "
    "client must refuse the text. seal_cases: the approving device seals plaintext_json "
    "(the exact UTF-8 bytes) with link_secret_hex as the AES-256-GCM key, "
    "nonce_hex, and the associated data of link_id and device_key_hex; the "
    "result is 'sealed'; the new device opens 'sealed' and gets 'expect' "
    "(an agent has 'ticket' only with the order ticket). "
    "rejected_sealed: the new device must refuse 'sealed' for link_id, "
    "device_key_hex and link_secret_hex, and pin nothing."
)

LINK_ID = "0123456789abcdef0123456789abcdef"
OTHER_LINK_ID = "fedcba9876543210fedcba9876543210"
LINK_SECRET = _secret("link secret")
OTHER_LINK_SECRET = _secret("other link secret")
LINK_NONCE = _secret("link nonce")[:12]
NEW_DEVICE = _key("new device static")
OTHER_AGENT_ID = "agent-test-0002"

APPROVAL_TICKET_DESCRIPTION = (
    "Mobaide approval ticket vectors (PROTOCOL.md, 'Secure channel approval "
    "ticket'). ticket_keys: X25519 of private_key_hex and public_key_hex gives "
    "shared_secret_hex, and HKDF-SHA256 of it gives ticket_key_hex; the approving "
    "device and the agent get the same key. tickets: the approving device with "
    "approver_private_hex makes 'ticket' for agent_id, agent_public_hex and "
    "device_key_hex from platform, device_id and ordered_at, with nonce_hex; "
    "plaintext_json is the exact UTF-8 plaintext and associated_data_hex the "
    "associated data; the new device sends 'open_request' on its requests "
    "connection. agent_cases (agent side only): an agent with agent_id and "
    "agent_private_hex, the clock 'now' (Unix seconds), the device list "
    "'devices', the removal records 'removals' and the setting refuse_browsers "
    "gets 'open_request' on a requests connection from the device key "
    "device_key_hex, which is not on the list, with the platform hello_platform "
    "in its hello; it answers the open result 'expect'."
)
TICKET_NONCE = _secret("ticket nonce")[:12]
TICKET_NOW = 1_700_000_000
OTHER_DEVICE = _key("other device static")
OTHER_DEVICE_ID = "00000000-0000-4000-8000-000000000002"


def build_device_link_vectors() -> dict:
    from mobaide.secure_channel.device_link import (
        ApprovalCode,
        LinkedAgent,
        LinkedAgents,
        b64url_encode,
        encode_approval_code,
        linked_agent_json,
        linked_agents_json,
        open_linked_agents,
        parse_approval_code,
        seal_plaintext,
    )

    device_key_hex = NEW_DEVICE.public_key.hex()
    secret_hex = LINK_SECRET.hex()

    def code_fields(code: ApprovalCode) -> dict[str, Any]:
        return {
            "link_id": code.link_id,
            "exp_unix": code.exp_unix,
            "device_key": code.device_key,
            "link_secret": code.link_secret,
            "device_id": code.device_id,
            "platform": code.platform,
            "device_name": code.name,
            "caps": list(code.caps),
        }

    ticket = ("ticket",)
    codes = [
        ("web_browser", ApprovalCode(LINK_ID, 1_700_000_600, device_key_hex, secret_hex, DEVICE_ID, "web", "Chrome on Mac", ticket)),
        ("unicode_name", ApprovalCode(LINK_ID, 1_700_000_600, device_key_hex, secret_hex, DEVICE_ID, "android", "Pixel 8 · Ünïcode 🚀", ticket)),
        ("name_with_bar", ApprovalCode(LINK_ID, 1_700_000_600, device_key_hex, secret_hex, DEVICE_ID, "ios", "Anna|iPhone", ticket)),
        ("two_caps", ApprovalCode(LINK_ID, 1_700_000_600, device_key_hex, secret_hex, DEVICE_ID, "ios", "iPhone", ("ticket", "later_2"))),
    ]
    encode_cases = []
    for name, code in codes:
        case = {"name": name, **code_fields(code), "expect": encode_approval_code(code)}
        encode_cases.append(case)

    # The rules of the first eight fields are the same for both tags. Their
    # cases use the code of older clients, which has no ninth field.
    good_caps = encode_approval_code(codes[0][1])
    good = encode_approval_code(replace(codes[0][1], caps=()))
    parts = good.split("|")

    def with_part(index: int, value: str) -> str:
        changed = list(parts)
        changed[index] = value
        return "|".join(changed)

    def with_caps(value: str) -> str:
        return "|".join([*good_caps.split("|")[:8], value])

    def parse_case(name: str, raw: str) -> dict:
        parsed = parse_approval_code(raw)
        return {
            "name": name,
            "raw": raw,
            "expect": None if parsed is None else code_fields(parsed),
        }

    lettered_device_id = "0a1b2c3d-4e5f-4a6b-8c7d-8e9fa0b1c2d3"
    parse_cases = [
        parse_case("web_browser", good_caps),
        parse_case("unicode_name", encode_cases[1]["expect"]),
        parse_case("name_with_bar", encode_cases[2]["expect"]),
        parse_case("two_caps", encode_cases[3]["expect"]),
        parse_case("caps_without_ticket", with_caps("later_2")),
        parse_case("eight_caps", with_caps(",".join(f"cap{i}" for i in range(8)))),
        parse_case("cap_of_16_characters", with_caps("ticket,abcdefghij012345")),
        parse_case("older_code_without_caps", good),
        parse_case("caps_empty", with_caps("")),
        parse_case("caps_upper_case", with_caps("Ticket")),
        parse_case("caps_name_twice", with_caps("ticket,ticket")),
        parse_case("caps_comma_at_the_end", with_caps("ticket,")),
        parse_case("caps_with_space", with_caps("ticket, later_2")),
        parse_case("cap_of_17_characters", with_caps("abcdefghij0123456")),
        parse_case("nine_caps", with_caps(",".join(f"cap{i}" for i in range(9)))),
        parse_case("caps_tag_with_eight_fields", "|".join(good_caps.split("|")[:8])),
        parse_case("caps_tag_with_ten_fields", good_caps + "|ticket"),
        parse_case("older_tag_with_caps", "|".join(["MOBAD", *good_caps.split("|")[1:]])),
        parse_case("lower_case_caps_tag", "|".join(["mobae", *good_caps.split("|")[1:]])),
        parse_case("device_id_upper_case_reads_lower", with_part(5, lettered_device_id.upper())),
        parse_case("negative_exp_unix", with_part(2, "-5")),
        parse_case("exp_unix_zero", with_part(2, "0")),
        parse_case("exp_unix_plus_sign", with_part(2, "+1700000600")),
        parse_case("exp_unix_leading_zero", with_part(2, "01700000600")),
        parse_case("exp_unix_minus_zero", with_part(2, "-0")),
        parse_case("exp_unix_other_digits", with_part(2, "\u0661\u0667\u0660\u0660")),
        parse_case("exp_unix_under_int64", with_part(2, "-9223372036854775809")),
        parse_case("wrong_tag", with_part(0, "MOBA2")),
        parse_case("lower_case_tag", with_part(0, "mobad")),
        parse_case("seven_fields", "|".join(parts[:7])),
        parse_case("nine_fields", good + "|"),
        parse_case("link_id_upper_case", with_part(1, LINK_ID.upper())),
        parse_case("link_id_too_short", with_part(1, LINK_ID[:31])),
        parse_case("exp_unix_not_a_number", with_part(2, "17e8")),
        parse_case("exp_unix_with_space", with_part(2, " 1700000600")),
        parse_case("exp_unix_over_int64", with_part(2, "9223372036854775808")),
        parse_case("device_key_upper_case", with_part(3, device_key_hex.upper())),
        parse_case("device_key_too_short", with_part(3, device_key_hex[:62])),
        parse_case("link_secret_not_hex", with_part(4, "z" * 64)),
        parse_case("device_id_without_dashes", with_part(5, DEVICE_ID.replace("-", ""))),
        parse_case("unknown_platform", with_part(6, "windows")),
        parse_case("platform_upper_case", with_part(6, "WEB")),
        parse_case("empty_name", with_part(7, "")),
        parse_case("name_with_padding", with_part(7, b64url_encode(b"Chrome") + "==")),
        parse_case("name_standard_base64", with_part(7, "Pz8/")),
        parse_case("name_not_canonical", with_part(7, "QR")),
        parse_case("name_bad_utf8", with_part(7, b64url_encode(b"\xff\xfe"))),
        parse_case("name_with_control_character", with_part(7, b64url_encode("Chrome\x1b[31m".encode()))),
        parse_case("name_101_characters", with_part(7, b64url_encode(("a" * 101).encode()))),
    ]

    linked = LinkedAgents(
        approved_by_name="Pixel 8",
        approved_by_platform="android",
        agents=(
            LinkedAgent(AGENT_ID, AGENT_STATIC.public_key.hex(), "sent"),
            LinkedAgent(OTHER_AGENT_ID, OTHER_AGENT_STATIC.public_key.hex(), "queued"),
        ),
    )
    none_linked = LinkedAgents("Firefox", "web", ())
    device_key = NEW_DEVICE.public_key
    ticket_text = _ticket(AGENT_ID, AGENT_STATIC, "web")
    ticket_linked = LinkedAgents(
        approved_by_name="Pixel 8",
        approved_by_platform="android",
        agents=(
            LinkedAgent(AGENT_ID, AGENT_STATIC.public_key.hex(), "ticket", ticket_text),
            LinkedAgent(OTHER_AGENT_ID, OTHER_AGENT_STATIC.public_key.hex(), "queued"),
        ),
    )

    def seal(plaintext: bytes, *, secret: bytes = LINK_SECRET, link_id: str = LINK_ID,
             key: bytes = device_key) -> str:
        return seal_plaintext(
            plaintext, link_secret=secret, link_id=link_id, device_key=key, nonce=LINK_NONCE
        )

    def expect(value: LinkedAgents) -> dict:
        return {
            "approved_by": {
                "name": value.approved_by_name,
                "platform": value.approved_by_platform,
            },
            "agents": [linked_agent_json(a) for a in value.agents],
        }

    # A ticket next to another order is a key that the new device ignores.
    stray_ticket = json.dumps(
        {
            "approved_by": {"name": "Pixel 8", "platform": "android"},
            "agents": [{**linked_agent_json(linked.agents[0]), "ticket": ticket_text}],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    seal_cases = []
    for name, value, plaintext in (
        ("two_agents", linked, linked_agents_json(linked)),
        ("no_agents", none_linked, linked_agents_json(none_linked)),
        ("ticket_and_queued", ticket_linked, linked_agents_json(ticket_linked)),
        ("ticket_with_another_order_is_ignored", replace(linked, agents=linked.agents[:1]), stray_ticket),
    ):
        sealed = seal(plaintext)
        opened = open_linked_agents(
            sealed, link_secret=LINK_SECRET, link_id=LINK_ID, device_key=device_key
        )
        assert opened == value
        seal_cases.append({
            "name": name,
            "link_id": LINK_ID,
            "device_key_hex": device_key.hex(),
            "link_secret_hex": secret_hex,
            "nonce_hex": LINK_NONCE.hex(),
            "plaintext_json": plaintext.decode("utf-8"),
            "sealed": sealed,
            "expect": expect(value),
        })

    good_plain = linked_agents_json(linked)
    good_sealed = seal(good_plain)

    def agents_json(agents: list[Any], approved_by: Any = None) -> bytes:
        value = {
            "approved_by": approved_by or {"name": "Pixel 8", "platform": "android"},
            "agents": agents,
        }
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    agent = {"agent_id": AGENT_ID, "agent_key": AGENT_STATIC.public_key.hex(), "order": "sent"}
    many = [
        {"agent_id": f"agent-{i:03d}", "agent_key": AGENT_STATIC.public_key.hex(), "order": "sent"}
        for i in range(65)
    ]
    raw = base64.urlsafe_b64decode(good_sealed + "=" * (-len(good_sealed) % 4))
    flipped = raw[:20] + bytes([raw[20] ^ 0x01]) + raw[21:]
    rejected = [
        ("wrong_link_secret", seal(good_plain, secret=OTHER_LINK_SECRET)),
        ("other_link_id", seal(good_plain, link_id=OTHER_LINK_ID)),
        ("other_device_key", seal(good_plain, key=OTHER_AGENT_STATIC.public_key)),
        ("changed_byte", b64url_encode(flipped)),
        ("cut_tag", b64url_encode(raw[:-1])),
        ("only_a_nonce", b64url_encode(raw[:12])),
        ("with_padding", good_sealed + "=" if len(good_sealed) % 4 else good_sealed + "=="),
        ("standard_base64", base64.b64encode(raw).decode("ascii")),
        ("empty", ""),
        ("not_json", seal(b"not json")),
        ("json_array", seal(b"[]")),
        ("no_approved_by", seal(json.dumps({"agents": [agent]}).encode())),
        ("approved_by_bad_name", seal(agents_json([agent], {"name": "a\u0007b", "platform": "ios"}))),
        ("approved_by_bad_platform", seal(agents_json([agent], {"name": "Pixel", "platform": "linux"}))),
        ("agents_not_a_list", seal(json.dumps({"approved_by": {"name": "P", "platform": "ios"}, "agents": {}}).encode())),
        ("agent_id_twice", seal(agents_json([agent, dict(agent)]))),
        ("agent_id_bad_character", seal(agents_json([{**agent, "agent_id": "agent/1"}]))),
        ("agent_key_upper_case", seal(agents_json([{**agent, "agent_key": agent["agent_key"].upper()}]))),
        ("agent_key_too_short", seal(agents_json([{**agent, "agent_key": agent["agent_key"][:62]}]))),
        ("unknown_order", seal(agents_json([{**agent, "order": "maybe"}]))),
        ("agent_entry_not_an_object", seal(agents_json(["agent-test-0001"]))),
        ("sixty_five_agents", seal(agents_json(many))),
        ("plaintext_over_the_limit", seal(agents_json([agent]) + b" " * 65_536)),
        ("order_ticket_without_ticket", seal(agents_json([{**agent, "order": "ticket"}]))),
        ("ticket_not_a_string", seal(agents_json([{**agent, "order": "ticket", "ticket": 7}]))),
        ("ticket_empty", seal(agents_json([{**agent, "order": "ticket", "ticket": ""}]))),
        ("ticket_standard_base64", seal(agents_json([{**agent, "order": "ticket", "ticket": "Pz8/"}]))),
        ("ticket_not_canonical", seal(agents_json([{**agent, "order": "ticket", "ticket": "QR"}]))),
        ("ticket_over_the_limit", seal(agents_json([{**agent, "order": "ticket", "ticket": "A" * 1028}]))),
    ]
    rejected_cases = []
    for name, sealed in rejected:
        try:
            open_linked_agents(
                sealed, link_secret=LINK_SECRET, link_id=LINK_ID, device_key=device_key
            )
        except ValueError:
            pass
        else:
            raise AssertionError(f"rejected case {name} opened")
        rejected_cases.append({
            "name": name,
            "link_id": LINK_ID,
            "device_key_hex": device_key.hex(),
            "link_secret_hex": secret_hex,
            "sealed": sealed,
        })

    return {
        "test_only": TEST_ONLY,
        "description": DEVICE_LINK_DESCRIPTION,
        "code_encode_cases": encode_cases,
        "code_parse_cases": parse_cases,
        "seal_cases": seal_cases,
        "rejected_sealed": rejected_cases,
    }


def _ticket(
    agent_id: str,
    agent_key: KeyPair,
    platform: str,
    *,
    device_id: str = DEVICE_ID,
    ordered_at: int = TICKET_NOW,
) -> str:
    """A ticket of the approving device ``DEVICE_STATIC`` for ``NEW_DEVICE``."""
    from mobaide.secure_channel.approval_ticket import make_ticket

    return make_ticket(
        approver_key=DEVICE_STATIC,
        agent_public_key=agent_key.public_key,
        agent_id=agent_id,
        device_key=NEW_DEVICE.public_key,
        platform=platform,
        device_id=device_id,
        ordered_at=ordered_at,
        nonce=TICKET_NONCE,
    )


def build_approval_ticket_vectors() -> dict:
    from mobaide.secure_channel.approval_ticket import (
        associated_data,
        open_ticket,
        parse_ticket,
        seal_ticket_plaintext,
        ticket_key,
        ticket_plaintext,
    )
    from mobaide.secure_channel.device_link import b64url_encode
    from mobaide.secure_channel.noise import dh

    approver, device = DEVICE_STATIC, NEW_DEVICE
    approver_hex = approver.public_key.hex()
    device_hex = device.public_key.hex()

    def key_case(name: str, private: KeyPair, public: KeyPair) -> dict:
        return {
            "name": name,
            "private_key_hex": private.private_key.hex(),
            "public_key_hex": public.public_key.hex(),
            "shared_secret_hex": dh(private.private_key, public.public_key).hex(),
            "ticket_key_hex": ticket_key(private.private_key, public.public_key).hex(),
        }

    ticket_keys = [
        key_case("approving_device_side", approver, AGENT_STATIC),
        key_case("agent_side", AGENT_STATIC, approver),
        key_case("other_agent", approver, OTHER_AGENT_STATIC),
    ]
    assert ticket_keys[0]["ticket_key_hex"] == ticket_keys[1]["ticket_key_hex"]
    assert ticket_keys[0]["ticket_key_hex"] != ticket_keys[2]["ticket_key_hex"]

    def ticket_case(name: str, agent_id: str, agent_key: KeyPair, platform: str) -> dict:
        text = _ticket(agent_id, agent_key, platform)
        grant = open_ticket(
            parse_ticket(text), agent_key=agent_key, agent_id=agent_id,
            device_key=device.public_key,
        )
        assert (grant.platform, grant.device_id, grant.ordered_at) == (
            platform, DEVICE_ID, TICKET_NOW,
        )
        return {
            "name": name,
            "agent_id": agent_id,
            "approver_private_hex": approver.private_key.hex(),
            "approver_public_hex": approver_hex,
            "agent_public_hex": agent_key.public_key.hex(),
            "device_key_hex": device_hex,
            "platform": platform,
            "device_id": DEVICE_ID,
            "ordered_at": TICKET_NOW,
            "nonce_hex": TICKET_NONCE.hex(),
            "associated_data_hex": associated_data(
                agent_id, approver.public_key, device.public_key
            ).hex(),
            "plaintext_json": ticket_plaintext(
                platform=platform, device_id=DEVICE_ID, ordered_at=TICKET_NOW
            ).decode("utf-8"),
            "ticket": text,
            "open_request": {"device_id": DEVICE_ID, "approval_ticket": text},
        }

    tickets = [
        ticket_case("web_browser", AGENT_ID, AGENT_STATIC, "web"),
        ticket_case("android_phone_at_the_other_agent", OTHER_AGENT_ID, OTHER_AGENT_STATIC, "android"),
        ticket_case("agent_id_of_64_characters", "A1_-" * 16, AGENT_STATIC, "ios"),
    ]

    phone = {"device_key": approver_hex, "platform": "android"}
    def refused(reason: str) -> dict:
        return {"ok": False, "error": "approval_refused", "reason": reason}

    invalid = refused("ticket_invalid")
    day = 24 * 3600

    def agent_case(
        name: str,
        expect: dict,
        *,
        ticket: object = None,
        platform: str = "web",
        hello_platform: str | None = None,
        device_key: KeyPair = device,
        device_id: str = DEVICE_ID,
        now: int = TICKET_NOW,
        devices: list[dict] | None = None,
        removals: list[dict] | None = None,
        refuse_browsers: bool = False,
        agent_id: str = AGENT_ID,
        agent_key: KeyPair = AGENT_STATIC,
        pairing_secret: str | None = None,
    ) -> dict:
        request: dict[str, object] = {
            "device_id": device_id,
            "approval_ticket": (
                _ticket(AGENT_ID, AGENT_STATIC, platform) if ticket is None else ticket
            ),
        }
        if pairing_secret is not None:
            request["pairing_secret"] = pairing_secret
        return {
            "name": name,
            "agent_id": agent_id,
            "agent_private_hex": agent_key.private_key.hex(),
            "now": now,
            "devices": [phone] if devices is None else devices,
            "removals": removals or [],
            "refuse_browsers": refuse_browsers,
            "device_key_hex": device_key.public_key.hex(),
            "hello_platform": hello_platform or platform,
            "open_request": request,
            "expect": expect,
        }

    def sealed_plaintext(plaintext: bytes) -> str:
        return seal_ticket_plaintext(
            plaintext, approver_key=approver, agent_public_key=AGENT_STATIC.public_key,
            agent_id=AGENT_ID, device_key=device.public_key, nonce=TICKET_NONCE,
        )

    def plain(**changes: object) -> bytes:
        value = {"v": 1, "platform": "web", "device_id": DEVICE_ID, "ordered_at": TICKET_NOW}
        value.update(changes)
        return _json_bytes({k: v for k, v in value.items() if v is not None})

    good = _ticket(AGENT_ID, AGENT_STATIC, "web")
    raw = base64.urlsafe_b64decode(good + "=" * (-len(good) % 4))
    other_phone = {"device_key": OTHER_DEVICE.public_key.hex(), "platform": "ios"}
    ok = {"ok": True}
    agent_cases = [
        agent_case("web_browser", ok),
        agent_case("android_phone", ok, platform="android"),
        agent_case("phone_while_browsers_are_refused", ok, platform="ios", refuse_browsers=True),
        agent_case("ordered_30_days_before", ok, now=TICKET_NOW + 30 * day),
        agent_case("ordered_1_day_after", ok, now=TICKET_NOW - day),
        agent_case(
            "removal_before_the_order", ok,
            removals=[{"removed_at": TICKET_NOW - 1, "device_key": device_hex}],
        ),
        agent_case("approver_not_on_the_list", refused("approver_not_enrolled"), devices=[]),
        agent_case(
            "approver_not_on_the_list_is_checked_before_the_tag",
            refused("approver_not_enrolled"),
            ticket=b64url_encode(raw[:50] + bytes([raw[50] ^ 0x01]) + raw[51:]),
            devices=[other_phone],
        ),
        agent_case(
            "approver_is_a_browser", refused("approver_is_browser"),
            devices=[{"device_key": approver_hex, "platform": "web"}],
        ),
        agent_case("ticket_of_another_device_key", invalid, device_key=OTHER_DEVICE),
        agent_case("ticket_for_another_agent_id", invalid, agent_id=OTHER_AGENT_ID),
        agent_case("ticket_for_another_agent_key", invalid, agent_key=OTHER_AGENT_STATIC),
        agent_case(
            "approver_key_changed_to_another_listed_phone", invalid,
            ticket=b64url_encode(raw[:1] + OTHER_DEVICE.public_key + raw[33:]),
            devices=[phone, other_phone],
        ),
        agent_case(
            "changed_byte", invalid,
            ticket=b64url_encode(raw[:50] + bytes([raw[50] ^ 0x01]) + raw[51:]),
        ),
        agent_case("version_2", invalid, ticket=b64url_encode(b"\x02" + raw[1:])),
        agent_case("cut_tag", invalid, ticket=b64url_encode(raw[:-1])),
        agent_case("only_a_header", invalid, ticket=b64url_encode(raw[:45])),
        agent_case("with_padding", invalid, ticket=good + "="),
        agent_case("standard_base64", invalid, ticket=base64.b64encode(raw).decode("ascii")),
        agent_case("over_the_limit", invalid, ticket="A" * 1028),
        agent_case("empty", invalid, ticket=""),
        agent_case("not_a_string", invalid, ticket=7),
        agent_case("platform_differs_from_the_hello", invalid, platform="android", hello_platform="ios"),
        agent_case("device_id_differs_from_the_open_request", invalid, device_id=OTHER_DEVICE_ID),
        agent_case("plaintext_version_2", invalid, ticket=sealed_plaintext(plain(v=2))),
        agent_case("plaintext_not_json", invalid, ticket=sealed_plaintext(b"not json")),
        agent_case("plaintext_without_ordered_at", invalid, ticket=sealed_plaintext(plain(ordered_at=None))),
        agent_case("ordered_at_not_an_integer", invalid, ticket=sealed_plaintext(plain(ordered_at=True))),
        agent_case("plaintext_with_an_unknown_platform", invalid, ticket=sealed_plaintext(plain(platform="linux"))),
        agent_case("ordered_more_than_30_days_before", refused("order_out_of_date"), now=TICKET_NOW + 30 * day + 1),
        agent_case("ordered_more_than_1_day_after", refused("order_out_of_date"), now=TICKET_NOW - day - 1),
        agent_case(
            "key_removed_at_the_time_of_the_order", refused("device_removed_later"),
            removals=[{"removed_at": TICKET_NOW, "device_key": device_hex}],
        ),
        agent_case(
            "device_id_removed_after_the_order", refused("device_removed_later"),
            removals=[{"removed_at": TICKET_NOW + 5, "device_id": DEVICE_ID}],
        ),
        agent_case(
            "browser_while_browsers_are_refused",
            {"ok": False, "error": "browsers_refused"},
            refuse_browsers=True,
        ),
        agent_case(
            "with_a_pairing_secret_too",
            {"ok": False, "error": "open_refused"},
            pairing_secret="00" * 32,
        ),
    ]

    return {
        "test_only": TEST_ONLY,
        "description": APPROVAL_TICKET_DESCRIPTION,
        "ticket_keys": ticket_keys,
        "tickets": tickets,
        "agent_cases": agent_cases,
    }


def build_vectors() -> dict[str, dict]:
    return {
        "handshake.json": build_handshake_vectors(),
        "low_order_keys.json": build_low_order_key_vectors(),
        "records.json": build_record_vectors(),
        "device_link.json": build_device_link_vectors(),
        "approval_ticket.json": build_approval_ticket_vectors(),
    }


def render(vectors: dict) -> str:
    return json.dumps(vectors, indent=2, ensure_ascii=False) + "\n"


def main() -> None:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    for name, vectors in build_vectors().items():
        (FIXTURE_DIR / name).write_text(render(vectors), encoding="utf-8")


if __name__ == "__main__":
    main()
