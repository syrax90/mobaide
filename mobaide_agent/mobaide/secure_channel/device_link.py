"""Device approval: the approval code and the sealed agent keys.

PROTOCOL.md, "Secure channel device approval". A new device shows an approval
code; an enrolled device of the same account scans it, makes an approval
ticket for each agent (or sends an add order to an agent that reads none), and
seals the agent keys with the code's link secret. The relay
carries the sealed value, but without the link secret it can neither read it
nor make one that the new device accepts.

The agent never runs this code: only devices do. It is the Python reference
that builds the shared test vectors and drives the end-to-end mock client.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .channel import DEVICE_PLATFORMS, DeviceHello

APPROVAL_CODE_TAG = "MOBAD"
# The code with a ninth field: what the new device can read.
APPROVAL_CODE_TAG_CAPS = "MOBAE"
CAP_TICKET = "ticket"
MAX_CAPS = 8
LINK_LABEL = b"MobaideDeviceLink"
LINK_VERSION = 1
LINK_SECRET_LEN = 32
NONCE_LEN = 12
TAG_LEN = 16
MAX_SEALED_CHARS = 131_072
MAX_PLAINTEXT_LEN = 65_536
MAX_AGENTS = 64
MAX_TICKET_CHARS = 1024
ORDER_SENT = "sent"
ORDER_QUEUED = "queued"
ORDER_TICKET = "ticket"
ORDERS = frozenset({ORDER_SENT, ORDER_QUEUED, ORDER_TICKET})

_LINK_ID = re.compile(r"\A[0-9a-f]{32}\Z")
_HEX_KEY = re.compile(r"\A[0-9a-f]{64}\Z")
_DEVICE_ID = re.compile(
    r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
_AGENT_ID = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_BASE64URL = re.compile(r"\A[A-Za-z0-9_-]+\Z")
_CAP = re.compile(r"\A[a-z0-9_]{1,16}\Z")
# Canonical decimal: no plus sign, no leading zero, no "-0".
_EXP_UNIX = re.compile(r"\A(?:0|-?[1-9][0-9]{0,18})\Z")
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


class DeviceLinkError(ValueError):
    """A sealed value that the new device must refuse as a whole."""


@dataclass(frozen=True)
class ApprovalCode:
    link_id: str
    exp_unix: int
    device_key: str
    link_secret: str
    device_id: str
    platform: str
    name: str
    # What the new device can read. Empty for a ``MOBAD`` code.
    caps: tuple[str, ...] = ()

    @property
    def reads_tickets(self) -> bool:
        return CAP_TICKET in self.caps


@dataclass(frozen=True)
class LinkedAgent:
    agent_id: str
    agent_key: str
    order: str
    # The approval ticket, with the order ``ticket`` only.
    ticket: str | None = None


@dataclass(frozen=True)
class LinkedAgents:
    approved_by_name: str
    approved_by_platform: str
    agents: tuple[LinkedAgent, ...]


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64url_decode(text: str) -> bytes | None:
    """Strict base64url with no padding: a value whose encoding is not the
    only one for its bytes is refused, so every implementation agrees."""
    if not _BASE64URL.match(text) or len(text) % 4 == 1:
        return None
    try:
        data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None
    return data if b64url_encode(data) == text else None


def is_ticket_text(value: object) -> bool:
    """The form of an approval ticket. Only the agent can tell whether it opens."""
    return (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_TICKET_CHARS
        and b64url_decode(value) is not None
    )


def _valid_caps(caps: tuple[str, ...]) -> bool:
    return (
        1 <= len(caps) <= MAX_CAPS
        and len(set(caps)) == len(caps)
        and all(_CAP.match(cap) for cap in caps)
    )


def _valid_name(name: str) -> bool:
    try:
        DeviceHello(name=name, platform="web")
    except ValueError:
        return False
    return True


def encode_approval_code(code: ApprovalCode) -> str:
    """``MOBAE|...`` for a code with caps, else the ``MOBAD|...`` of older clients."""
    if not _valid_name(code.name):
        raise ValueError("device name breaks the name rule")
    name = b64url_encode(code.name.encode("utf-8"))
    fields = (
        f"{code.link_id}|{code.exp_unix}|{code.device_key}"
        f"|{code.link_secret}|{code.device_id}|{code.platform}|{name}"
    )
    if not code.caps:
        return f"{APPROVAL_CODE_TAG}|{fields}"
    if not _valid_caps(code.caps):
        raise ValueError("caps break the caps rule")
    return f"{APPROVAL_CODE_TAG_CAPS}|{fields}|{','.join(code.caps)}"


def parse_approval_code(text: str) -> ApprovalCode | None:
    """Parse a ``MOBAE|...`` or ``MOBAD|...`` text. ``None`` for any text
    that breaks a rule."""
    parts = text.split("|")
    if parts[0] == APPROVAL_CODE_TAG_CAPS and len(parts) == 9:
        caps = tuple(parts.pop().split(","))
        if not _valid_caps(caps):
            return None
    elif parts[0] == APPROVAL_CODE_TAG and len(parts) == 8:
        caps = ()
    else:
        return None
    _, link_id, exp_str, device_key, secret, device_id, platform, name_b64 = parts
    if not _LINK_ID.match(link_id):
        return None
    if not _EXP_UNIX.match(exp_str):
        return None
    exp_unix = int(exp_str)
    if not _INT64_MIN <= exp_unix <= _INT64_MAX:
        return None
    if not _HEX_KEY.match(device_key) or not _HEX_KEY.match(secret):
        return None
    if not _DEVICE_ID.match(device_id) or platform not in DEVICE_PLATFORMS:
        return None
    raw_name = b64url_decode(name_b64)
    if raw_name is None:
        return None
    try:
        name = raw_name.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not _valid_name(name):
        return None
    return ApprovalCode(
        link_id=link_id,
        exp_unix=exp_unix,
        device_key=device_key,
        link_secret=secret,
        device_id=device_id.lower(),
        platform=platform,
        name=name,
        caps=caps,
    )


def new_link_secret() -> bytes:
    return os.urandom(LINK_SECRET_LEN)


def associated_data(link_id: str, device_key: bytes) -> bytes:
    if not _LINK_ID.match(link_id) or len(device_key) != 32:
        raise ValueError("link_id or device_key has a wrong form")
    return LINK_LABEL + bytes([LINK_VERSION]) + link_id.encode("ascii") + device_key


def seal_plaintext(
    plaintext: bytes,
    *,
    link_secret: bytes,
    link_id: str,
    device_key: bytes,
    nonce: bytes | None = None,
) -> str:
    """Seal any bytes. Tests use it to make values that the receiver refuses."""
    if len(link_secret) != LINK_SECRET_LEN:
        raise ValueError("the link secret has 32 bytes")
    nonce = os.urandom(NONCE_LEN) if nonce is None else nonce
    if len(nonce) != NONCE_LEN:
        raise ValueError("the nonce has 12 bytes")
    sealed = AESGCM(link_secret).encrypt(
        nonce, plaintext, associated_data(link_id, device_key)
    )
    return b64url_encode(nonce + sealed)


def linked_agent_json(agent: LinkedAgent) -> dict[str, str]:
    value = {"agent_id": agent.agent_id, "agent_key": agent.agent_key, "order": agent.order}
    if agent.ticket is not None:
        value["ticket"] = agent.ticket
    return value


def linked_agents_json(linked: LinkedAgents) -> bytes:
    value = {
        "approved_by": {
            "name": linked.approved_by_name,
            "platform": linked.approved_by_platform,
        },
        "agents": [linked_agent_json(a) for a in linked.agents],
    }
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def seal_linked_agents(
    linked: LinkedAgents,
    *,
    link_secret: bytes,
    link_id: str,
    device_key: bytes,
    nonce: bytes | None = None,
) -> str:
    """The approving device's side: seal the agent keys for the new device."""
    _check_linked_agents(linked)
    return seal_plaintext(
        linked_agents_json(linked),
        link_secret=link_secret,
        link_id=link_id,
        device_key=device_key,
        nonce=nonce,
    )


def open_linked_agents(
    sealed: str, *, link_secret: bytes, link_id: str, device_key: bytes
) -> LinkedAgents:
    """The new device's side. Raises ``DeviceLinkError`` for any fault."""
    if not isinstance(sealed, str) or not 1 <= len(sealed) <= MAX_SEALED_CHARS:
        raise DeviceLinkError("sealed value has a wrong length")
    raw = b64url_decode(sealed)
    if raw is None or len(raw) < NONCE_LEN + TAG_LEN:
        raise DeviceLinkError("sealed value is not base64url")
    try:
        plaintext = AESGCM(link_secret).decrypt(
            raw[:NONCE_LEN], raw[NONCE_LEN:], associated_data(link_id, device_key)
        )
    except (InvalidTag, ValueError) as exc:
        raise DeviceLinkError("sealed value does not open") from exc
    if len(plaintext) > MAX_PLAINTEXT_LEN:
        raise DeviceLinkError("plaintext is too long")
    try:
        value = json.loads(plaintext.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise DeviceLinkError("plaintext is not JSON") from exc
    linked = _linked_agents_from_json(value)
    _check_linked_agents(linked)
    return linked


def _linked_agents_from_json(value: object) -> LinkedAgents:
    if not isinstance(value, dict):
        raise DeviceLinkError("plaintext is not an object")
    approved_by, agents = value.get("approved_by"), value.get("agents")
    if not isinstance(approved_by, dict) or not isinstance(agents, list):
        raise DeviceLinkError("plaintext has a wrong shape")
    name, platform = approved_by.get("name"), approved_by.get("platform")
    if not isinstance(name, str) or not isinstance(platform, str):
        raise DeviceLinkError("approved_by has a wrong shape")
    items: list[LinkedAgent] = []
    for item in agents:
        if not isinstance(item, dict):
            raise DeviceLinkError("an agent entry is not an object")
        agent_id, agent_key, order = (
            item.get("agent_id"), item.get("agent_key"), item.get("order")
        )
        if (
            not isinstance(agent_id, str)
            or not isinstance(agent_key, str)
            or not isinstance(order, str)
        ):
            raise DeviceLinkError("an agent entry has a wrong shape")
        # Another order has no ticket: a key that it does not know is ignored.
        ticket = item.get("ticket") if order == ORDER_TICKET else None
        if order == ORDER_TICKET and not isinstance(ticket, str):
            raise DeviceLinkError("an agent entry has no ticket")
        items.append(
            LinkedAgent(agent_id=agent_id, agent_key=agent_key, order=order, ticket=ticket)
        )
    return LinkedAgents(
        approved_by_name=name, approved_by_platform=platform, agents=tuple(items)
    )


def _check_linked_agents(linked: LinkedAgents) -> None:
    if not _valid_name(linked.approved_by_name):
        raise DeviceLinkError("approved_by name breaks the name rule")
    if linked.approved_by_platform not in DEVICE_PLATFORMS:
        raise DeviceLinkError("approved_by platform is unknown")
    if len(linked.agents) > MAX_AGENTS:
        raise DeviceLinkError("too many agents")
    seen: set[str] = set()
    for agent in linked.agents:
        if not _AGENT_ID.match(agent.agent_id) or agent.agent_id in seen:
            raise DeviceLinkError("an agent ID is not valid or occurs twice")
        if not _HEX_KEY.match(agent.agent_key) or agent.order not in ORDERS:
            raise DeviceLinkError("an agent entry breaks a rule")
        if agent.order == ORDER_TICKET:
            if not is_ticket_text(agent.ticket):
                raise DeviceLinkError("a ticket has a wrong form")
        elif agent.ticket is not None:
            raise DeviceLinkError("only the order ticket has a ticket")
        seen.add(agent.agent_id)


__all__ = [
    "APPROVAL_CODE_TAG",
    "APPROVAL_CODE_TAG_CAPS",
    "ApprovalCode",
    "CAP_TICKET",
    "DeviceLinkError",
    "LinkedAgent",
    "LinkedAgents",
    "MAX_TICKET_CHARS",
    "ORDER_QUEUED",
    "ORDER_SENT",
    "ORDER_TICKET",
    "associated_data",
    "b64url_decode",
    "b64url_encode",
    "encode_approval_code",
    "is_ticket_text",
    "linked_agent_json",
    "new_link_secret",
    "open_linked_agents",
    "parse_approval_code",
    "seal_linked_agents",
    "seal_plaintext",
]
