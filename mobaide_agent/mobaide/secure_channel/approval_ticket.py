"""Approval tickets (PROTOCOL.md, "Secure channel approval ticket").

The new device brings a ticket to the agent in its open request. Only the approving device and
the agent can make its key (an X25519 agreement of their long-term keys), and the associated data
binds it to one agent ID and the new device key, so it is useless to another device, another
agent, and the relay. The agent only opens tickets; ``make_ticket`` is the phone-side reference
for the shared test vectors and the end-to-end mock client.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .channel import DEVICE_PLATFORMS
from .device_link import b64url_decode, b64url_encode, is_ticket_text
from .noise import DH_LEN, HASH_LEN, TAG_LEN, KeyPair, NoiseError, dh
from .store import DEVICE_ID_PATTERN

TICKET_LABEL = b"MobaideApprovalTicket"
TICKET_VERSION = 1
NONCE_LEN = 12
_HEADER_LEN = 1 + DH_LEN + NONCE_LEN
_AGENT_ID_MAX_BYTES = 255

REASON_INVALID = "ticket_invalid"
REASON_APPROVER_NOT_ENROLLED = "approver_not_enrolled"
REASON_APPROVER_IS_BROWSER = "approver_is_browser"
REASON_OUT_OF_DATE = "order_out_of_date"
REASON_REMOVED_LATER = "device_removed_later"


class TicketInvalid(ValueError):
    """A ticket that has a wrong form or does not open (``ticket_invalid``)."""


@dataclass(frozen=True)
class SealedTicket:
    """The parts of the wire form. Nothing in it is authentic yet."""

    approver_key: bytes
    nonce: bytes
    ciphertext: bytes


@dataclass(frozen=True)
class TicketGrant:
    """What the approving device approved, after the tag check."""

    platform: str
    device_id: str
    ordered_at: int


def ticket_key(private_key: bytes, public_key: bytes) -> bytes:
    """HKDF-SHA256 of the X25519 secret, with an empty salt and the label as info.

    The approving device calls it with its private key and the agent key, the
    agent with its private key and the approver key. Both get the same value.
    """
    try:
        secret = dh(private_key, public_key)
    except NoiseError as exc:
        raise TicketInvalid("key agreement failed") from exc
    pseudo_random_key = hmac.new(bytes(HASH_LEN), secret, hashlib.sha256).digest()
    return hmac.new(pseudo_random_key, TICKET_LABEL + b"\x01", hashlib.sha256).digest()


def associated_data(agent_id: str, approver_key: bytes, device_key: bytes) -> bytes:
    agent = agent_id.encode("utf-8")
    if (
        not 1 <= len(agent) <= _AGENT_ID_MAX_BYTES
        or len(approver_key) != DH_LEN
        or len(device_key) != DH_LEN
    ):
        raise ValueError("agent_id, approver_key or device_key has a wrong form")
    return (
        TICKET_LABEL
        + bytes([TICKET_VERSION, len(agent)])
        + agent
        + approver_key
        + device_key
    )


def ticket_plaintext(*, platform: str, device_id: str, ordered_at: int) -> bytes:
    value = {
        "v": TICKET_VERSION,
        "platform": platform,
        "device_id": device_id,
        "ordered_at": ordered_at,
    }
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def seal_ticket_plaintext(
    plaintext: bytes,
    *,
    approver_key: KeyPair,
    agent_public_key: bytes,
    agent_id: str,
    device_key: bytes,
    nonce: bytes | None = None,
) -> str:
    """Seal any bytes as a ticket. Tests use it to make tickets that the agent refuses."""
    nonce = os.urandom(NONCE_LEN) if nonce is None else nonce
    if len(nonce) != NONCE_LEN:
        raise ValueError("the nonce has 12 bytes")
    key = ticket_key(approver_key.private_key, agent_public_key)
    sealed = AESGCM(key).encrypt(
        nonce, plaintext, associated_data(agent_id, approver_key.public_key, device_key)
    )
    return b64url_encode(bytes([TICKET_VERSION]) + approver_key.public_key + nonce + sealed)


def make_ticket(
    *,
    approver_key: KeyPair,
    agent_public_key: bytes,
    agent_id: str,
    device_key: bytes,
    platform: str,
    device_id: str,
    ordered_at: int,
    nonce: bytes | None = None,
) -> str:
    """The approving device's side: one ticket for one agent and one new device."""
    if platform not in DEVICE_PLATFORMS or DEVICE_ID_PATTERN.match(device_id) is None:
        raise ValueError("platform or device_id has a wrong form")
    return seal_ticket_plaintext(
        ticket_plaintext(
            platform=platform, device_id=device_id.lower(), ordered_at=ordered_at
        ),
        approver_key=approver_key,
        agent_public_key=agent_public_key,
        agent_id=agent_id,
        device_key=device_key,
        nonce=nonce,
    )


def parse_ticket(ticket: object) -> SealedTicket:
    """Split the wire form. The approver key in it only selects a device record."""
    raw = b64url_decode(ticket) if isinstance(ticket, str) and is_ticket_text(ticket) else None
    if raw is None or len(raw) < _HEADER_LEN + TAG_LEN or raw[0] != TICKET_VERSION:
        raise TicketInvalid("the ticket has a wrong form")
    return SealedTicket(
        approver_key=raw[1 : 1 + DH_LEN],
        nonce=raw[1 + DH_LEN : _HEADER_LEN],
        ciphertext=raw[_HEADER_LEN:],
    )


def open_ticket(
    sealed: SealedTicket, *, agent_key: KeyPair, agent_id: str, device_key: bytes
) -> TicketGrant:
    """The agent's side: check the tag, then read what was approved.

    ``device_key`` is the key that the new device proved in its handshake.
    """
    key = ticket_key(agent_key.private_key, sealed.approver_key)
    try:
        plaintext = AESGCM(key).decrypt(
            sealed.nonce,
            sealed.ciphertext,
            associated_data(agent_id, sealed.approver_key, device_key),
        )
    except (InvalidTag, ValueError) as exc:
        raise TicketInvalid("the ticket does not open") from exc
    try:
        value = json.loads(plaintext.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise TicketInvalid("the ticket is not JSON") from exc
    if not isinstance(value, dict):
        raise TicketInvalid("the ticket is not an object")
    version, platform = value.get("v"), value.get("platform")
    device_id, ordered_at = value.get("device_id"), value.get("ordered_at")
    if (
        isinstance(version, bool)
        or version != TICKET_VERSION
        or not isinstance(platform, str)
        or platform not in DEVICE_PLATFORMS
        or not isinstance(device_id, str)
        or DEVICE_ID_PATTERN.match(device_id) is None
        or not isinstance(ordered_at, int)
        or isinstance(ordered_at, bool)
    ):
        raise TicketInvalid("the ticket breaks a rule")
    return TicketGrant(platform=platform, device_id=device_id.lower(), ordered_at=ordered_at)


__all__ = [
    "REASON_APPROVER_IS_BROWSER",
    "REASON_APPROVER_NOT_ENROLLED",
    "REASON_INVALID",
    "REASON_OUT_OF_DATE",
    "REASON_REMOVED_LATER",
    "SealedTicket",
    "TicketGrant",
    "TicketInvalid",
    "associated_data",
    "make_ticket",
    "open_ticket",
    "parse_ticket",
    "seal_ticket_plaintext",
    "ticket_key",
    "ticket_plaintext",
]
