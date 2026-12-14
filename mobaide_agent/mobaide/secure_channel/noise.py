"""``Noise_IK_25519_AESGCM_SHA256``: the handshake and its transport ciphers.

Written from revision 34 of the Noise specification. X25519 and AES-256-GCM
come from the ``cryptography`` package, SHA-256 and HMAC from the standard
library.

Pattern IK, the device starts::

    <- s
    ...
    -> e, es, s, ss
    <- e, ee, se
"""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROTOCOL_NAME = b"Noise_IK_25519_AESGCM_SHA256"
DH_LEN = 32
HASH_LEN = 32
TAG_LEN = 16
MAX_NOISE_MESSAGE_LEN = 65535

_ENCRYPTED_KEY_LEN = DH_LEN + TAG_LEN
MESSAGE_1_MIN_LEN = DH_LEN + _ENCRYPTED_KEY_LEN + TAG_LEN
MESSAGE_2_MIN_LEN = DH_LEN + TAG_LEN

# The specification reserves the highest nonce value.
_MAX_NONCE = 2**64 - 1


class NoiseError(Exception):
    """A handshake message or a record failed a check.

    The connection must close. The text never holds key material.
    """


@dataclass(frozen=True)
class KeyPair:
    """An X25519 key pair as raw 32-byte values."""

    private_key: bytes = field(repr=False)
    public_key: bytes

    @classmethod
    def generate(cls) -> KeyPair:
        return cls._from_key(X25519PrivateKey.generate())

    @classmethod
    def from_private_key(cls, private_key: bytes) -> KeyPair:
        if len(private_key) != DH_LEN:
            raise ValueError("an X25519 private key has 32 bytes")
        return cls._from_key(X25519PrivateKey.from_private_bytes(bytes(private_key)))

    @classmethod
    def _from_key(cls, key: X25519PrivateKey) -> KeyPair:
        return cls(key.private_bytes_raw(), key.public_key().public_bytes_raw())


def dh(private_key: bytes, public_key: bytes) -> bytes:
    """X25519. Refuses a public key that gives the all-zero secret."""
    if len(public_key) != DH_LEN:
        raise NoiseError("public key has a wrong length")
    try:
        shared = X25519PrivateKey.from_private_bytes(bytes(private_key)).exchange(
            X25519PublicKey.from_public_bytes(bytes(public_key))
        )
    except ValueError as exc:
        raise NoiseError("key agreement failed") from exc
    if hmac.compare_digest(shared, bytes(DH_LEN)):
        raise NoiseError("key agreement failed")
    return shared


def _hkdf2(chaining_key: bytes, input_key_material: bytes) -> tuple[bytes, bytes]:
    temp_key = hmac.new(chaining_key, input_key_material, hashlib.sha256).digest()
    out1 = hmac.new(temp_key, b"\x01", hashlib.sha256).digest()
    out2 = hmac.new(temp_key, out1 + b"\x02", hashlib.sha256).digest()
    return out1, out2


class CipherState:
    """One direction of AES-256-GCM with the Noise counter as the nonce.

    Not thread-safe: two calls at one time can use one nonce.
    ``SecureChannel`` holds a lock for each direction.
    """

    def __init__(self, key: bytes | None = None) -> None:
        self._aead = AESGCM(bytes(key)) if key is not None else None
        self._nonce = 0

    def _next_nonce(self) -> bytes:
        if self._nonce >= _MAX_NONCE:
            raise NoiseError("nonce space is used up")
        return b"\x00\x00\x00\x00" + self._nonce.to_bytes(8, "big")

    def encrypt(self, associated_data: bytes, plaintext: bytes) -> bytes:
        if self._aead is None:
            raise NoiseError("cipher has no key")
        ciphertext = self._aead.encrypt(
            self._next_nonce(), bytes(plaintext), bytes(associated_data)
        )
        self._nonce += 1
        return ciphertext

    def decrypt(self, associated_data: bytes, ciphertext: bytes) -> bytes:
        if self._aead is None:
            raise NoiseError("cipher has no key")
        try:
            plaintext = self._aead.decrypt(
                self._next_nonce(), bytes(ciphertext), bytes(associated_data)
            )
        except (InvalidTag, ValueError) as exc:
            raise NoiseError("message failed authentication") from exc
        self._nonce += 1
        return plaintext


class _SymmetricState:
    def __init__(self) -> None:
        self.hash = PROTOCOL_NAME.ljust(HASH_LEN, b"\x00")
        self.chaining_key = self.hash
        self.cipher = CipherState()

    def mix_key(self, input_key_material: bytes) -> None:
        self.chaining_key, key = _hkdf2(self.chaining_key, input_key_material)
        self.cipher = CipherState(key)

    def mix_hash(self, data: bytes) -> None:
        self.hash = hashlib.sha256(self.hash + data).digest()

    def encrypt_and_hash(self, plaintext: bytes) -> bytes:
        ciphertext = self.cipher.encrypt(self.hash, plaintext)
        self.mix_hash(ciphertext)
        return ciphertext

    def decrypt_and_hash(self, ciphertext: bytes) -> bytes:
        plaintext = self.cipher.decrypt(self.hash, ciphertext)
        self.mix_hash(ciphertext)
        return plaintext

    def split(self) -> tuple[CipherState, CipherState]:
        key1, key2 = _hkdf2(self.chaining_key, b"")
        return CipherState(key1), CipherState(key2)


class _Handshake:
    def __init__(self, prologue: bytes, responder_public_key: bytes) -> None:
        self._state = _SymmetricState()
        self._state.mix_hash(bytes(prologue))
        self._state.mix_hash(bytes(responder_public_key))
        self._step = 0
        self._ciphers: tuple[CipherState, CipherState] | None = None

    def _enter(self, step: int) -> None:
        if self._step != step:
            raise NoiseError("handshake message out of order")
        # A failed step leaves the state unusable: the caller must start again.
        self._step = -1

    def _finish(self) -> None:
        self._ciphers = self._state.split()
        self._step = 2

    @property
    def handshake_hash(self) -> bytes:
        """The channel binding value. Valid after the second message."""
        if self._ciphers is None:
            raise NoiseError("handshake is not complete")
        return self._state.hash


class InitiatorHandshake(_Handshake):
    """The device side.

    ``ephemeral`` exists for test vectors only: production code never passes it.
    """

    def __init__(
        self,
        *,
        static: KeyPair,
        remote_static: bytes,
        prologue: bytes,
        ephemeral: KeyPair | None = None,
    ) -> None:
        if len(remote_static) != DH_LEN:
            raise ValueError("an X25519 public key has 32 bytes")
        super().__init__(prologue, remote_static)
        self._static = static
        self._remote_static = bytes(remote_static)
        self._ephemeral = ephemeral or KeyPair.generate()

    def write_message_1(self, payload: bytes = b"") -> bytes:
        if len(payload) > MAX_NOISE_MESSAGE_LEN - MESSAGE_1_MIN_LEN:
            raise ValueError("handshake payload is too long")
        self._enter(0)
        state = self._state
        state.mix_hash(self._ephemeral.public_key)
        state.mix_key(dh(self._ephemeral.private_key, self._remote_static))
        encrypted_static = state.encrypt_and_hash(self._static.public_key)
        state.mix_key(dh(self._static.private_key, self._remote_static))
        encrypted_payload = state.encrypt_and_hash(payload)
        self._step = 1
        return self._ephemeral.public_key + encrypted_static + encrypted_payload

    def read_message_2(self, message: bytes) -> bytes:
        self._enter(1)
        if not MESSAGE_2_MIN_LEN <= len(message) <= MAX_NOISE_MESSAGE_LEN:
            raise NoiseError("handshake message has a wrong length")
        message = bytes(message)
        state = self._state
        remote_ephemeral = message[:DH_LEN]
        state.mix_hash(remote_ephemeral)
        state.mix_key(dh(self._ephemeral.private_key, remote_ephemeral))
        state.mix_key(dh(self._static.private_key, remote_ephemeral))
        payload = state.decrypt_and_hash(message[DH_LEN:])
        self._finish()
        return payload

    def split(self) -> tuple[CipherState, CipherState]:
        """``(send, receive)`` ciphers for the device."""
        if self._ciphers is None:
            raise NoiseError("handshake is not complete")
        return self._ciphers


class ResponderHandshake(_Handshake):
    """The agent side.

    ``ephemeral`` exists for test vectors only: production code never passes it.
    """

    def __init__(
        self,
        *,
        static: KeyPair,
        prologue: bytes,
        ephemeral: KeyPair | None = None,
    ) -> None:
        super().__init__(prologue, static.public_key)
        self._static = static
        self._ephemeral = ephemeral or KeyPair.generate()
        self._remote_ephemeral = b""
        self._remote_static = b""

    @property
    def remote_static(self) -> bytes:
        """The device public key. Valid after the first message."""
        if not self._remote_static:
            raise NoiseError("the first handshake message is not read yet")
        return self._remote_static

    def read_message_1(self, message: bytes) -> bytes:
        self._enter(0)
        if not MESSAGE_1_MIN_LEN <= len(message) <= MAX_NOISE_MESSAGE_LEN:
            raise NoiseError("handshake message has a wrong length")
        message = bytes(message)
        state = self._state
        remote_ephemeral = message[:DH_LEN]
        state.mix_hash(remote_ephemeral)
        state.mix_key(dh(self._static.private_key, remote_ephemeral))
        remote_static = state.decrypt_and_hash(
            message[DH_LEN : DH_LEN + _ENCRYPTED_KEY_LEN]
        )
        state.mix_key(dh(self._static.private_key, remote_static))
        payload = state.decrypt_and_hash(message[DH_LEN + _ENCRYPTED_KEY_LEN :])
        self._remote_ephemeral = remote_ephemeral
        self._remote_static = remote_static
        self._step = 1
        return payload

    def write_message_2(self, payload: bytes = b"") -> bytes:
        if len(payload) > MAX_NOISE_MESSAGE_LEN - MESSAGE_2_MIN_LEN:
            raise ValueError("handshake payload is too long")
        self._enter(1)
        state = self._state
        state.mix_hash(self._ephemeral.public_key)
        state.mix_key(dh(self._ephemeral.private_key, self._remote_ephemeral))
        state.mix_key(dh(self._ephemeral.private_key, self._remote_static))
        encrypted_payload = state.encrypt_and_hash(payload)
        self._finish()
        return self._ephemeral.public_key + encrypted_payload

    def split(self) -> tuple[CipherState, CipherState]:
        """``(send, receive)`` ciphers for the agent."""
        if self._ciphers is None:
            raise NoiseError("handshake is not complete")
        receive, send = self._ciphers
        return send, receive
