"""The Mobaide layer over the Noise handshake: prologue, device hello, records.

A failed check on wire data raises ``NoiseError``: close the connection. A
caller value that cannot be used raises ``ValueError``; nothing went on the wire.
"""
from __future__ import annotations

import enum
import json
import threading
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass

from .noise import (
    DH_LEN,
    MAX_NOISE_MESSAGE_LEN,
    TAG_LEN,
    CipherState,
    InitiatorHandshake,
    KeyPair,
    NoiseError,
    ResponderHandshake,
)

CHANNEL_LABEL = b"MobaideSecureChannel"
CHANNEL_VERSION = 1

MAX_RECORD_LEN = MAX_NOISE_MESSAGE_LEN
MAX_FRAGMENT_BODY_LEN = MAX_RECORD_LEN - TAG_LEN - 1
MAX_MESSAGE_LEN = 16 * 1024 * 1024

MAX_DEVICE_HELLO_LEN = 1024
MAX_DEVICE_NAME_CHARS = 100
DEVICE_PLATFORMS = frozenset({"android", "ios", "web"})
FALLBACK_DEVICE_NAME = "Unknown device"

_KIND_FINAL = 0x00
_KIND_MORE = 0x01
_KIND_PING = 0x02
_PING_BODY_LEN = 8
_MAX_ID_LEN = 255
# Control, format, surrogate, line separator, paragraph separator.
_FORBIDDEN_NAME_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


class Purpose(enum.IntEnum):
    """What one connection carries. The first four values match the tunnel channels."""

    SESSION_IO = 0x01
    SESSIONS_LIST = 0x02
    EVENTS = 0x03
    AUTOSCAN = 0x04
    REQUESTS = 0x05


def build_prologue(purpose: Purpose, agent_id: str, session_id: str = "") -> bytes:
    """The handshake prologue. Both sides build it from what they know themselves."""
    purpose = Purpose(purpose)
    agent = agent_id.encode("utf-8")
    session = session_id.encode("utf-8")
    if not 1 <= len(agent) <= _MAX_ID_LEN:
        raise ValueError("agent_id must have 1 to 255 bytes")
    if len(session) > _MAX_ID_LEN:
        raise ValueError("session_id must have at most 255 bytes")
    if (purpose is Purpose.SESSION_IO) != bool(session):
        raise ValueError("only a session connection has a session_id")
    return (
        CHANNEL_LABEL
        + bytes([CHANNEL_VERSION, purpose, len(agent)])
        + agent
        + bytes([len(session)])
        + session
    )


def _is_forbidden_in_a_name(character: str) -> bool:
    return unicodedata.category(character) in _FORBIDDEN_NAME_CATEGORIES


def clean_device_name(raw: str) -> str:
    """Make a device name that the agent accepts from any text.

    The name goes to a terminal and to prompts at the computer, so it must
    hold no control or format character.
    """
    kept = "".join(c for c in raw if not _is_forbidden_in_a_name(c)).strip(" ")
    return kept[:MAX_DEVICE_NAME_CHARS].strip(" ") or FALLBACK_DEVICE_NAME


@dataclass(frozen=True)
class DeviceHello:
    """The payload of the first handshake message."""

    name: str
    platform: str

    def __post_init__(self) -> None:
        if not 1 <= len(self.name) <= MAX_DEVICE_NAME_CHARS:
            raise ValueError("device name must have 1 to 100 characters")
        if any(_is_forbidden_in_a_name(c) for c in self.name):
            raise ValueError("device name holds a character that is not allowed")
        if self.platform not in DEVICE_PLATFORMS:
            raise ValueError("unknown device platform")

    def encode(self) -> bytes:
        payload = json.dumps(
            {"name": self.name, "platform": self.platform},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(payload) > MAX_DEVICE_HELLO_LEN:
            raise ValueError("device hello is too long")
        return payload

    @classmethod
    def decode(cls, payload: bytes) -> DeviceHello:
        if len(payload) > MAX_DEVICE_HELLO_LEN:
            raise NoiseError("device hello is too long")
        try:
            value = json.loads(payload.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise NoiseError("device hello is not valid JSON") from exc
        if not isinstance(value, dict):
            raise NoiseError("device hello is not an object")
        name, platform = value.get("name"), value.get("platform")
        if not isinstance(name, str) or not isinstance(platform, str):
            raise NoiseError("device hello has a wrong shape")
        try:
            return cls(name=name, platform=platform)
        except ValueError as exc:
            raise NoiseError(str(exc)) from exc


def fragment_message(message: bytes) -> list[bytes]:
    """Split one message into record plaintexts, each with its kind byte."""
    if len(message) > MAX_MESSAGE_LEN:
        raise ValueError("message is too long")
    message = bytes(message)
    fragments: list[bytes] = []
    offset = 0
    while len(message) - offset > MAX_FRAGMENT_BODY_LEN:
        fragments.append(
            bytes([_KIND_MORE]) + message[offset : offset + MAX_FRAGMENT_BODY_LEN]
        )
        offset += MAX_FRAGMENT_BODY_LEN
    fragments.append(bytes([_KIND_FINAL]) + message[offset:])
    return fragments


class Reassembler:
    """Joins record plaintexts back into messages."""

    def __init__(self, max_message_len: int = MAX_MESSAGE_LEN) -> None:
        self._max_message_len = max_message_len
        self._parts: list[bytes] = []
        self._size = 0

    def feed(self, plaintext: bytes) -> bytes | None:
        """Return the message when ``plaintext`` completes one, else ``None``."""
        if not plaintext:
            raise NoiseError("record has no kind byte")
        kind, body = plaintext[0], plaintext[1:]
        if kind == _KIND_MORE:
            if len(body) != MAX_FRAGMENT_BODY_LEN:
                raise NoiseError("fragment is not full")
        elif kind == _KIND_FINAL:
            if self._parts and not body:
                raise NoiseError("last fragment is empty")
        else:
            raise NoiseError("unknown record kind")
        if self._size + len(body) > self._max_message_len:
            raise NoiseError("message is too long")
        self._parts.append(body)
        self._size += len(body)
        if kind == _KIND_MORE:
            return None
        message = b"".join(self._parts)
        self._parts = []
        self._size = 0
        return message


class SecureChannel:
    """The two record ciphers of one connection, after the handshake.

    Each direction has its own lock; a failed record poisons the channel, and
    every later call raises. Send the records of one ``seal`` call together and
    in order, a ping included, through one writer. The channel has no timer:
    the caller pings and checks ``records_acked``.
    """

    def __init__(
        self,
        send: CipherState,
        receive: CipherState,
        handshake_hash: bytes,
        *,
        max_message_len: int = MAX_MESSAGE_LEN,
    ) -> None:
        self._send = send
        self._receive = receive
        self._reassembler = Reassembler(max_message_len)
        self._send_lock = threading.Lock()
        self._receive_lock = threading.Lock()
        self._sent_first = False
        self._received_first = False
        self._failed = False
        self._records_sent = 0
        self._records_received = 0
        self._records_acked = 0
        self.handshake_hash = handshake_hash

    @property
    def records_sent(self) -> int:
        """How many records this side made. Record ``i`` is the ``i``-th, from 0."""
        return self._records_sent

    @property
    def records_acked(self) -> int:
        """The other side confirmed every record with a number below this value."""
        return self._records_acked

    def seal(self, message: bytes) -> list[bytes]:
        """Encrypt one message into records.

        The first message of a connection must fit in one record.
        """
        fragments = fragment_message(message)
        with self._send_lock:
            if not self._sent_first and len(fragments) != 1:
                raise ValueError("the first message must fit in one record")
            records = self._encrypt(fragments)
            self._sent_first = True
            return records

    def seal_each(self, message: bytes) -> Iterator[bytes]:
        """Encrypt one message, one record at each step.

        A record exists only when the caller asks for it. So the caller can
        wait between two fragments and send a ping there: the ping then takes
        the next counter. Send each record before the next step, and finish
        one message before the next ``seal`` or ``seal_each``.
        """
        fragments = fragment_message(message)
        if not self._sent_first and len(fragments) != 1:
            raise ValueError("the first message must fit in one record")
        for fragment in fragments:
            with self._send_lock:
                record = self._encrypt([fragment])[0]
                self._sent_first = True
            yield record

    def ping(self) -> bytes:
        """A record with no message. It confirms the records received so far."""
        with self._send_lock:
            if not self._sent_first:
                raise ValueError("a ping cannot be the first record")
            count = self._records_received.to_bytes(_PING_BODY_LEN, "big")
            return self._encrypt([bytes([_KIND_PING]) + count])[0]

    def open(self, record: bytes) -> bytes | None:
        """Decrypt the next record. Return the message it completes, else ``None``."""
        with self._receive_lock:
            self._check_usable()
            try:
                if not TAG_LEN < len(record) <= MAX_RECORD_LEN:
                    raise NoiseError("record has a wrong length")
                plaintext = self._receive.decrypt(b"", record)
                self._records_received += 1
                kind = plaintext[0]
                if not self._received_first:
                    if kind != _KIND_FINAL:
                        raise NoiseError("the first record must hold a complete message")
                    self._received_first = True
                if kind != _KIND_PING:
                    return self._reassembler.feed(plaintext)
                if len(plaintext) != 1 + _PING_BODY_LEN:
                    raise NoiseError("a ping has a wrong length")
                count = int.from_bytes(plaintext[1:], "big")
                if not self._records_acked <= count <= self._records_sent:
                    raise NoiseError("a ping has a wrong count")
                self._records_acked = count
                return None
            except Exception:
                self._failed = True
                raise

    def _encrypt(self, plaintexts: list[bytes]) -> list[bytes]:
        self._check_usable()
        try:
            records = [self._send.encrypt(b"", plaintext) for plaintext in plaintexts]
        except Exception:
            self._failed = True
            raise
        self._records_sent += len(records)
        return records

    def _check_usable(self) -> None:
        if self._failed:
            raise NoiseError("the channel failed earlier")


class DeviceHandshake:
    """The device side of one connection.

    ``ephemeral`` exists for test vectors only: production code never passes it.
    """

    def __init__(
        self,
        *,
        device_key: KeyPair,
        agent_public_key: bytes,
        prologue: bytes,
        ephemeral: KeyPair | None = None,
    ) -> None:
        self._noise = InitiatorHandshake(
            static=device_key,
            remote_static=agent_public_key,
            prologue=prologue,
            ephemeral=ephemeral,
        )

    def start(self, hello: DeviceHello) -> bytes:
        """The first handshake message."""
        return self._noise.write_message_1(hello.encode())

    def finish(self, message_2: bytes) -> SecureChannel:
        if self._noise.read_message_2(message_2):
            raise NoiseError("the second handshake message must carry no payload")
        send, receive = self._noise.split()
        return SecureChannel(send, receive, self._noise.handshake_hash)


class AgentHandshake:
    """The agent side of one connection.

    The handshake alone proves nothing to act on: a first message can be a
    replay. The agent treats the device as present only after the first record
    of the returned channel opens.

    ``ephemeral`` exists for test vectors only: production code never passes it.
    """

    def __init__(
        self,
        *,
        agent_key: KeyPair,
        prologue: bytes,
        ephemeral: KeyPair | None = None,
    ) -> None:
        self._noise = ResponderHandshake(
            static=agent_key, prologue=prologue, ephemeral=ephemeral
        )
        self._hello_refused = False

    def receive(self, message_1: bytes) -> tuple[bytes, DeviceHello]:
        """Return the device public key and the hello of the first message."""
        payload = self._noise.read_message_1(message_1)
        try:
            hello = DeviceHello.decode(payload)
        except NoiseError:
            self._hello_refused = True
            raise
        return self._noise.remote_static, hello

    def respond(self) -> tuple[bytes, SecureChannel]:
        """Return the second handshake message and the channel."""
        if self._hello_refused:
            raise NoiseError("the first handshake message was refused")
        message_2 = self._noise.write_message_2()
        send, receive = self._noise.split()
        return message_2, SecureChannel(send, receive, self._noise.handshake_hash)


__all__ = [
    "CHANNEL_LABEL",
    "CHANNEL_VERSION",
    "DH_LEN",
    "MAX_FRAGMENT_BODY_LEN",
    "MAX_MESSAGE_LEN",
    "MAX_RECORD_LEN",
    "AgentHandshake",
    "DeviceHandshake",
    "DeviceHello",
    "Purpose",
    "Reassembler",
    "SecureChannel",
    "build_prologue",
    "clean_device_name",
    "fragment_message",
]
