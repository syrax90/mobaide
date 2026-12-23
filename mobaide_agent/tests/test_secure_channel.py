"""Python arm of the secure channel test vectors (PROTOCOL.md "proto-v8").

The files in ``tests/protocol_fixtures/secure_channel/`` are shared with
Android, iOS and web. The agent is the only side that answers a handshake, so
``rejected_message_1`` runs only here. Every key comes from the fixtures or is
made at run time.
"""
from __future__ import annotations

import hashlib
import json

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from mobaide.secure_channel import noise
from mobaide.secure_channel.approval_ticket import make_ticket, ticket_key
from mobaide.secure_channel.channel import (
    MAX_FRAGMENT_BODY_LEN,
    MAX_MESSAGE_LEN,
    MAX_RECORD_LEN,
    AgentHandshake,
    DeviceHandshake,
    DeviceHello,
    Purpose,
    SecureChannel,
    build_prologue,
    clean_device_name,
    fragment_message,
)
from mobaide.secure_channel.device_link import b64url_decode
from mobaide.secure_channel.noise import (
    CipherState,
    InitiatorHandshake,
    KeyPair,
    NoiseError,
    ResponderHandshake,
)
from tests.secure_channel_vectors import FIXTURE_DIR, build_vectors, pattern_bytes, render

_BUILT_FILES = (
    "handshake.json",
    "low_order_keys.json",
    "records.json",
    "device_link.json",
    "approval_ticket.json",
)


def _read(name: str) -> dict:
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


_PUBLIC = _read("noise_ik_public.json")
_HANDSHAKE = _read("handshake.json")
_LOW_ORDER = _read("low_order_keys.json")
_RECORDS = _read("records.json")
_DEVICE_LINK = _read("device_link.json")
_APPROVAL_TICKET = _read("approval_ticket.json")
_KEYS = _HANDSHAKE["keys"]
_RECORD_KEY = bytes.fromhex(_RECORDS["key_hex"])


def _named(cases: list[dict]) -> list:
    assert cases, "a vector list with no cases would assert nothing"
    return [pytest.param(case, id=case["name"]) for case in cases]


def _key(name: str) -> KeyPair:
    return KeyPair.from_private_key(bytes.fromhex(_KEYS[f"{name}_private_hex"]))


def _prologue(case: dict) -> bytes:
    return build_prologue(Purpose(case["purpose"]), case["agent_id"], case["session_id"])


def _device(case: dict, agent_public_key: bytes | None = None) -> DeviceHandshake:
    return DeviceHandshake(
        device_key=_key("device_static"),
        agent_public_key=agent_public_key or bytes.fromhex(_KEYS["agent_static_public_hex"]),
        prologue=_prologue(case),
        ephemeral=_key("device_ephemeral"),
    )


def _agent(case: dict) -> AgentHandshake:
    return AgentHandshake(
        agent_key=_key("agent_static"),
        prologue=_prologue(case),
        ephemeral=_key("agent_ephemeral"),
    )


def _receiver(max_message_len: int = MAX_MESSAGE_LEN) -> SecureChannel:
    return SecureChannel(
        CipherState(_RECORD_KEY),
        CipherState(_RECORD_KEY),
        b"",
        max_message_len=max_message_len,
    )


@pytest.mark.parametrize("name", _BUILT_FILES)
def test_committed_vectors_equal_what_the_builder_makes(name: str):
    committed = (FIXTURE_DIR / name).read_text(encoding="utf-8")

    assert render(build_vectors()[name]) == committed, (
        "run `python -m tests.secure_channel_vectors` from mobaide_agent/ "
        "and change PROTOCOL.md in the same commit"
    )


@pytest.mark.parametrize(
    "doc",
    [_PUBLIC, _HANDSHAKE, _LOW_ORDER, _RECORDS, _DEVICE_LINK, _APPROVAL_TICKET],
    ids=["public", *_BUILT_FILES],
)
def test_every_vector_file_is_marked_test_only(doc: dict):
    assert doc["test_only"].startswith("TEST-ONLY")


def test_a_public_vector_pins_the_handshake_hash():
    assert any("handshake_hash_hex" in vector for vector in _PUBLIC["vectors"])


@pytest.mark.parametrize("vector", _named(_PUBLIC["vectors"]))
def test_public_noise_vector_passes_on_both_roles(vector: dict):
    prologue = bytes.fromhex(vector["prologue_hex"])
    initiator_static = KeyPair.from_private_key(
        bytes.fromhex(vector["initiator_static_private_hex"])
    )
    initiator = InitiatorHandshake(
        static=initiator_static,
        remote_static=bytes.fromhex(vector["responder_static_public_hex"]),
        prologue=prologue,
        ephemeral=KeyPair.from_private_key(
            bytes.fromhex(vector["initiator_ephemeral_private_hex"])
        ),
    )
    responder = ResponderHandshake(
        static=KeyPair.from_private_key(bytes.fromhex(vector["responder_static_private_hex"])),
        prologue=prologue,
        ephemeral=KeyPair.from_private_key(
            bytes.fromhex(vector["responder_ephemeral_private_hex"])
        ),
    )
    messages = [
        (bytes.fromhex(m["payload_hex"]), bytes.fromhex(m["ciphertext_hex"]))
        for m in vector["messages"]
    ]
    (payload_1, message_1), (payload_2, message_2), *transport = messages
    assert transport, "the vector must exercise the transport ciphers"

    assert initiator.write_message_1(payload_1) == message_1
    assert responder.read_message_1(message_1) == payload_1
    assert responder.remote_static == initiator_static.public_key
    assert responder.write_message_2(payload_2) == message_2
    assert initiator.read_message_2(message_2) == payload_2

    assert initiator.handshake_hash == responder.handshake_hash
    if "handshake_hash_hex" in vector:
        assert initiator.handshake_hash.hex() == vector["handshake_hash_hex"]

    initiator_send, initiator_receive = initiator.split()
    responder_send, responder_receive = responder.split()
    for index, (payload, ciphertext) in enumerate(transport):
        send, receive = (
            (initiator_send, responder_receive)
            if index % 2 == 0
            else (responder_send, initiator_receive)
        )
        assert send.encrypt(b"", payload) == ciphertext
        assert receive.decrypt(b"", ciphertext) == payload


@pytest.mark.parametrize("case", _named(_HANDSHAKE["prologues"]))
def test_prologue_vector(case: dict):
    assert _prologue(case).hex() == case["prologue_hex"]


@pytest.mark.parametrize("case", _named(_HANDSHAKE["handshakes"]))
def test_handshake_vector_gives_the_same_bytes_on_both_sides(case: dict):
    hello = DeviceHello(**case["device_hello"])
    device, agent = _device(case), _agent(case)

    message_1 = device.start(hello)
    assert message_1.hex() == case["message_1_hex"]
    assert agent.receive(message_1) == (
        bytes.fromhex(_KEYS["device_static_public_hex"]),
        hello,
    )
    message_2, agent_channel = agent.respond()
    assert message_2.hex() == case["message_2_hex"]
    device_channel = device.finish(message_2)
    assert device_channel.handshake_hash.hex() == case["handshake_hash_hex"]
    assert agent_channel.handshake_hash.hex() == case["handshake_hash_hex"]

    assert case["records"]
    for record in case["records"]:
        source, sink = (
            (device_channel, agent_channel)
            if record["from"] == "device"
            else (agent_channel, device_channel)
        )
        if record.get("ping"):
            ping = source.ping()
            assert ping.hex() == record["record_hex"]
            assert sink.open(ping) is None
            assert sink.records_acked == record["count"]
            continue
        message = bytes.fromhex(record["message_hex"])
        sealed = source.seal(message)
        assert [r.hex() for r in sealed] == [record["record_hex"]]
        assert sink.open(sealed[0]) == message


@pytest.mark.parametrize("case", _named(_HANDSHAKE["rejected_message_1"]))
def test_agent_refuses_a_bad_first_message(case: dict):
    agent = _agent(case)

    with pytest.raises(NoiseError):
        agent.receive(bytes.fromhex(case["message_1_hex"]))


def test_agent_accepts_the_first_message_the_rejected_ones_are_made_from():
    """Without this, a responder that refuses everything would pass the table above."""
    base = next(
        case
        for case in _HANDSHAKE["handshakes"]
        if case["name"] == _HANDSHAKE["rejected_message_2_handshake"]
    )
    rejected = _HANDSHAKE["rejected_message_1"][0]
    assert _prologue(rejected) == _prologue(base)

    _agent(rejected).receive(bytes.fromhex(base["message_1_hex"]))


@pytest.mark.parametrize("case", _named(_HANDSHAKE["rejected_message_2"]))
def test_device_refuses_a_bad_second_message(case: dict):
    base = next(
        handshake
        for handshake in _HANDSHAKE["handshakes"]
        if handshake["name"] == _HANDSHAKE["rejected_message_2_handshake"]
    )
    pinned = case.get("agent_static_public_hex")
    device = _device(base, bytes.fromhex(pinned) if pinned else None)
    device.start(DeviceHello(**base["device_hello"]))

    with pytest.raises(NoiseError):
        device.finish(bytes.fromhex(case["message_2_hex"]))
    with pytest.raises(NoiseError):
        device.finish(bytes.fromhex(base["message_2_hex"]))


def _low_order_base() -> dict:
    return next(c for c in _HANDSHAKE["handshakes"] if c["name"] == _LOW_ORDER["handshake"])


@pytest.mark.parametrize("case", _named(_LOW_ORDER["keys"]))
def test_both_sides_refuse_a_key_that_gives_the_all_zero_secret(case: dict):
    base = _low_order_base()
    hello = DeviceHello(**base["device_hello"])

    with pytest.raises(NoiseError):
        _agent(base).receive(bytes.fromhex(case["message_1_hex"]))
    device = _device(base)
    device.start(hello)
    with pytest.raises(NoiseError):
        device.finish(bytes.fromhex(case["message_2_hex"]))
    with pytest.raises(NoiseError):
        _device(base, bytes.fromhex(case["public_key_hex"])).start(hello)


@pytest.mark.parametrize("case", _named(_LOW_ORDER["keys"]))
def test_only_the_check_for_the_all_zero_secret_refuses_the_low_order_messages(
    case: dict, monkeypatch: pytest.MonkeyPatch
):
    """Without this, a message that fails its tag anyway would pass the test above."""
    checked = noise.dh

    def unchecked(private_key: bytes, public_key: bytes) -> bytes:
        try:
            return checked(private_key, public_key)
        except NoiseError:
            return bytes(32)

    monkeypatch.setattr(noise, "dh", unchecked)
    base = _low_order_base()

    _agent(base).receive(bytes.fromhex(case["message_1_hex"]))
    device = _device(base)
    device.start(DeviceHello(**base["device_hello"]))
    device.finish(bytes.fromhex(case["message_2_hex"]))


def test_fresh_ephemeral_keys_give_each_handshake_its_own_hash():
    case = _HANDSHAKE["handshakes"][0]
    hello = DeviceHello(**case["device_hello"])
    device_key, agent_key = _key("device_static"), _key("agent_static")
    prologue = _prologue(case)
    hashes = set()
    for _ in range(2):
        device = DeviceHandshake(
            device_key=device_key, agent_public_key=agent_key.public_key, prologue=prologue
        )
        agent = AgentHandshake(agent_key=agent_key, prologue=prologue)
        agent.receive(device.start(hello))
        message_2, agent_channel = agent.respond()
        device_channel = device.finish(message_2)
        assert device_channel.handshake_hash == agent_channel.handshake_hash
        hashes.add(device_channel.handshake_hash)

    assert len(hashes) == 2
    assert bytes.fromhex(case["handshake_hash_hex"]) not in hashes


def test_record_stream_vector_seals_and_opens_in_order():
    sender = _receiver()
    receiver = _receiver()
    assert _RECORDS["stream"]

    for case in _RECORDS["stream"]:
        expected = case["records"]
        if case.get("ping"):
            message = None
            assert [(r["kind"], r["body_len"]) for r in expected] == [("ping", 8)]
            records = [sender.ping()]
        else:
            if "message_hex" in case:
                message = bytes.fromhex(case["message_hex"])
            else:
                assert case["message_pattern"] == "index_mod_251"
                message = pattern_bytes(case["message_len"])
            assert [
                {"kind": "more" if fragment[0] else "final", "body_len": len(fragment) - 1}
                for fragment in fragment_message(message)
            ] == [{"kind": r["kind"], "body_len": r["body_len"]} for r in expected], case["name"]
            records = sender.seal(message)
        assert len(records) == len(expected), case["name"]
        for record, entry in zip(records, expected):
            if "record_hex" in entry:
                assert record.hex() == entry["record_hex"], case["name"]
            else:
                assert hashlib.sha256(record).hexdigest() == entry["record_sha256_hex"], case["name"]

        opened = [receiver.open(record) for record in records]
        assert opened == [None] * (len(records) - 1) + [message], case["name"]


def test_shared_limits_equal_the_constants():
    assert _RECORDS["limits"] == {
        "max_record_len": MAX_RECORD_LEN,
        "max_fragment_body_len": MAX_FRAGMENT_BODY_LEN,
        "max_message_len": MAX_MESSAGE_LEN,
    }


def test_the_first_record_of_a_channel_is_one_complete_message():
    channel = _receiver()

    with pytest.raises(ValueError):
        channel.ping()
    with pytest.raises(ValueError):
        channel.seal(bytes(MAX_FRAGMENT_BODY_LEN + 1))

    # Neither refusal used a nonce or closed the channel.
    first = _RECORDS["stream"][0]
    assert [r.hex() for r in channel.seal(bytes.fromhex(first["message_hex"]))] == [
        first["records"][0]["record_hex"]
    ]


def test_a_ping_count_never_goes_back():
    peer = CipherState(_RECORD_KEY)
    first, count_1, count_0 = (
        peer.encrypt(b"", plaintext)
        for plaintext in (b"\x00first", b"\x02" + (1).to_bytes(8, "big"), b"\x02" + bytes(8))
    )
    channel = _receiver()
    channel.seal(b"one record, so a count of 1 is possible")
    channel.open(first)

    assert channel.open(count_1) is None
    assert (channel.records_sent, channel.records_acked) == (1, 1)
    with pytest.raises(NoiseError):
        channel.open(count_0)


@pytest.mark.parametrize("case", _named(_HANDSHAKE["device_names"]))
def test_device_name_vector(case: dict):
    clean = clean_device_name(case["raw"])

    assert clean == case["clean"]
    DeviceHello(name=clean, platform="web")


def test_agent_does_not_answer_after_it_refused_a_hello():
    case = next(
        c for c in _HANDSHAKE["rejected_message_1"] if c["name"] == "hello_is_not_json"
    )
    agent = _agent(case)
    with pytest.raises(NoiseError):
        agent.receive(bytes.fromhex(case["message_1_hex"]))

    with pytest.raises(NoiseError):
        agent.respond()


def _record_bytes(entry: dict) -> bytes:
    if "hex" in entry:
        return bytes.fromhex(entry["hex"])
    if "blob" in entry:
        return bytes.fromhex(_RECORDS["blobs"][f"{entry['blob']}_hex"])
    return bytes(entry["zero_bytes"])


@pytest.mark.parametrize("case", _named(_RECORDS["rejected_records"]))
def test_channel_refuses_a_bad_record_and_stays_closed(case: dict):
    channel = _receiver(case.get("max_message_len", MAX_MESSAGE_LEN))
    records = [_record_bytes(entry) for entry in case["records"]]
    accepted = case["accepted_records"]
    assert accepted < len(records)

    for record in records[:accepted]:
        channel.open(record)
    with pytest.raises(NoiseError):
        channel.open(records[accepted])

    # The record a fresh channel takes first: only the failed state refuses it
    # where the refusal above left the counter at zero.
    replayed = next(c for c in _RECORDS["rejected_records"] if c["name"] == "replayed")
    with pytest.raises(NoiseError):
        channel.open(_record_bytes(replayed["records"][0]))
    with pytest.raises(NoiseError):
        channel.seal(b"")


# The builder writes into the vectors what the agent's own parser gives. The
# three clients follow the vectors, so this table keeps a parser mistake out.
_CAPS_OF_A_CODE = {
    "web_browser": ["ticket"],
    "two_caps": ["ticket", "later_2"],
    "caps_without_ticket": ["later_2"],
    "eight_caps": [f"cap{i}" for i in range(8)],
    "cap_of_16_characters": ["ticket", "abcdefghij012345"],
    "older_code_without_caps": [],
    **dict.fromkeys(
        (
            "caps_empty",
            "caps_upper_case",
            "caps_name_twice",
            "caps_comma_at_the_end",
            "caps_with_space",
            "cap_of_17_characters",
            "nine_caps",
            "caps_tag_with_eight_fields",
            "caps_tag_with_ten_fields",
            "older_tag_with_caps",
            "lower_case_caps_tag",
        )
    ),
}


def test_approval_code_vectors_hold_the_caps_rule_of_the_contract():
    cases = {case["name"]: case for case in _DEVICE_LINK["code_parse_cases"]}

    read = {
        name: cases[name]["expect"] and cases[name]["expect"]["caps"]
        for name in _CAPS_OF_A_CODE
    }

    assert read == _CAPS_OF_A_CODE
    assert cases["older_code_without_caps"]["raw"].startswith("MOBAD|")
    assert all(
        case["expect"].startswith("MOBAE|") and case["expect"].endswith("|" + ",".join(case["caps"]))
        for case in _DEVICE_LINK["code_encode_cases"]
    )


def _library_ticket_key(private_key_hex: str, public_key_hex: str) -> tuple[bytes, bytes]:
    """The shared secret and the ticket key, with the library's X25519 and
    HKDF and none of the agent's code."""
    secret = X25519PrivateKey.from_private_bytes(bytes.fromhex(private_key_hex)).exchange(
        X25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
    )
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"MobaideApprovalTicket"
    ).derive(secret)
    return secret, key


@pytest.mark.parametrize("case", _named(_APPROVAL_TICKET["ticket_keys"]))
def test_ticket_key_vector_is_rfc_5869_hkdf_of_the_x25519_secret(case: dict):
    secret, key = _library_ticket_key(case["private_key_hex"], case["public_key_hex"])

    assert secret.hex() == case["shared_secret_hex"]
    assert key.hex() == case["ticket_key_hex"]
    assert (
        ticket_key(
            bytes.fromhex(case["private_key_hex"]), bytes.fromhex(case["public_key_hex"])
        )
        == key
    )


@pytest.mark.parametrize("case", _named(_APPROVAL_TICKET["tickets"]))
def test_ticket_vector_has_the_parts_that_the_contract_names(case: dict):
    approver = KeyPair.from_private_key(bytes.fromhex(case["approver_private_hex"]))
    device_key = bytes.fromhex(case["device_key_hex"])
    nonce = bytes.fromhex(case["nonce_hex"])
    agent_id = case["agent_id"].encode("utf-8")
    associated_data = (
        b"MobaideApprovalTicket"
        + bytes([1, len(agent_id)])
        + agent_id
        + approver.public_key
        + device_key
    )
    _, key = _library_ticket_key(case["approver_private_hex"], case["agent_public_hex"])
    raw = b64url_decode(case["ticket"])

    assert len(case["ticket"]) <= 1024
    assert raw[:45] == b"\x01" + approver.public_key + nonce
    assert AESGCM(key).decrypt(nonce, raw[45:], associated_data) == case[
        "plaintext_json"
    ].encode("utf-8")
    assert json.loads(case["plaintext_json"]) == {
        "v": 1,
        "platform": case["platform"],
        "device_id": case["device_id"],
        "ordered_at": case["ordered_at"],
    }
    assert associated_data.hex() == case["associated_data_hex"]
    assert approver.public_key.hex() == case["approver_public_hex"]
    assert case["open_request"] == {
        "device_id": case["device_id"],
        "approval_ticket": case["ticket"],
    }
    assert (
        make_ticket(
            approver_key=approver,
            agent_public_key=bytes.fromhex(case["agent_public_hex"]),
            agent_id=case["agent_id"],
            device_key=device_key,
            platform=case["platform"],
            device_id=case["device_id"],
            ordered_at=case["ordered_at"],
            nonce=nonce,
        )
        == case["ticket"]
    )
