"""The preview session cookie of one preview host.

The value is a signed token (HS256 under a key derived from the relay's JWT
secret, so it can never pass as another token of this server). It names the
account, the device, the agent, the grant and the label it was issued for,
and the issue time of the mobile token that asked for the launch: a device
revoked after that time loses its previews, as its mobile token does. A signed
value survives a relay restart; the access check reads the live state.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import jwt

if TYPE_CHECKING:
    from ..config import CentralServerConfig

PREVIEW_COOKIE_SECURE = "__Host-mobaide_preview"
PREVIEW_COOKIE_INSECURE = "mobaide_preview"
# Both names are relay-owned on a preview host: neither reaches the dev
# server, and neither may be set by it.
PREVIEW_COOKIE_NAMES = frozenset({PREVIEW_COOKIE_SECURE, PREVIEW_COOKIE_INSECURE})
# The longest life of a grant.
COOKIE_MAX_AGE = 24 * 3600

_TOKEN_TYPE = "preview"
_ALGORITHM = "HS256"


@dataclass(frozen=True)
class PreviewPass:
    user_id: str
    device_id: str
    agent_id: str
    grant_id: str
    label: str
    # ``iat`` of the mobile token that asked for the launch.
    token_iat: int


def preview_cookie_name(config: "CentralServerConfig") -> str:
    return PREVIEW_COOKIE_INSECURE if config.preview_insecure_http else PREVIEW_COOKIE_SECURE


def signing_key(jwt_secret: str) -> bytes:
    return hmac.new(jwt_secret.encode("utf-8"), b"mobaide-preview-cookie-v1", hashlib.sha256).digest()


def mint_pass(key: bytes, preview_pass: PreviewPass, *, now: int | None = None) -> str:
    issued = int(time.time()) if now is None else now
    return jwt.encode(
        {
            "typ": _TOKEN_TYPE,
            "u": preview_pass.user_id,
            "d": preview_pass.device_id,
            "a": preview_pass.agent_id,
            "g": preview_pass.grant_id,
            "l": preview_pass.label,
            "t": preview_pass.token_iat,
            "iat": issued,
            "exp": issued + COOKIE_MAX_AGE,
        },
        key,
        algorithm=_ALGORITHM,
    )


def read_pass(key: bytes, value: str | None) -> PreviewPass | None:
    """The pass in a cookie value, or None when it is missing, forged,
    expired or of another shape."""
    if not value or len(value) > 4096:
        return None
    try:
        claims = jwt.decode(
            value, key, algorithms=[_ALGORITHM], options={"require": ["exp", "iat"]}
        )
    except jwt.InvalidTokenError:
        return None
    if claims.get("typ") != _TOKEN_TYPE:
        return None
    strings: list[str] = []
    for name in ("u", "d", "a", "g", "l"):
        value = claims.get(name)
        if not isinstance(value, str) or not value:
            return None
        strings.append(value)
    token_iat = claims.get("t")
    if not isinstance(token_iat, int) or isinstance(token_iat, bool):
        return None
    user_id, device_id, agent_id, grant_id, label = strings
    return PreviewPass(user_id, device_id, agent_id, grant_id, label, token_iat)


def cookie_header(name: str, value: str, *, secure: bool) -> str:
    """A ``Set-Cookie`` value: host-only (no ``Domain``), the whole host, not
    readable by the page, and sent on top-level navigations from elsewhere."""
    parts = [f"{name}={value}", "Path=/", f"Max-Age={COOKIE_MAX_AGE}", "HttpOnly", "SameSite=Lax"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def read_cookie(cookie_headers: list[str], name: str) -> str | None:
    """The value of cookie ``name`` in the ``Cookie`` header lines."""
    for line in cookie_headers:
        for part in line.split(";"):
            key, sep, value = part.strip().partition("=")
            if sep and key == name:
                return value
    return None


def without_preview_cookies(cookie_headers: list[str]) -> str | None:
    """One ``Cookie`` header with every other cookie, or None when only relay
    cookies were there."""
    kept: list[str] = []
    for line in cookie_headers:
        for part in line.split(";"):
            pair = part.strip()
            if not pair:
                continue
            if pair.partition("=")[0].strip() in PREVIEW_COOKIE_NAMES:
                continue
            kept.append(pair)
    return "; ".join(kept) if kept else None
