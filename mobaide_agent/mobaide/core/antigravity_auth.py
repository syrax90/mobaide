"""The optional Gemini API key for Antigravity.

``agy`` has no key store: it reads the key from ``GEMINI_API_KEY`` (terminal; also
needs ``"modelProvider": "gemini"`` in its settings) or from ``_meta.apiKey`` of
ACP ``authenticate`` (chat). The agent keeps one key per PC in a ``0600`` file of
its state folder, plus four switches in ``agent_settings.json`` that pick where
it is used; all are off by default.
"""
from __future__ import annotations

import json
import logging
import os
import re
import ssl
import sys
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args

import certifi
import httpx

from mobaide._http import USER_AGENT
from mobaide.agent._env_writer import atomic_write, restrict_perms
from mobaide.agent.settings.store import load_settings, save_setting

logger = logging.getLogger(__name__)

GEMINI_KEY_ENV = "GEMINI_API_KEY"
# The ACP sign-in method of ``agy acp`` that reads the key.
GEMINI_AUTH_METHOD = "gemini-api-key"
KEY_FILE_NAME = "antigravity-gemini-key"
KEY_SETTINGS_FILE_NAME = "antigravity-key-settings.json"
KEY_SETTINGS = {"modelProvider": "gemini"}
USE_FOR_SETTING = "antigravity_use_for"
# Where the key can be used, in the order clients show them.
AntigravityKeyUse = Literal["chat", "terminal", "auto_scan", "voice_cleanup"]
KEY_USES: tuple[AntigravityKeyUse, ...] = get_args(AntigravityKeyUse)
KEY_MAX = 512
CHECK_TIMEOUT = 10.0
GEMINI_BASE_URL_ENV = "GOOGLE_GEMINI_BASE_URL"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
_REASON_MAX = 300
# A key is one token of printable ASCII: anything else is a paste error.
_KEY_SHAPE = re.compile(r"^[\x21-\x7e]+$")

KeyCheck = Callable[[str], Awaitable[tuple[bool | None, str]]]


@dataclass(frozen=True)
class CheckedKey:
    """A key that passed the shape check and Google did not refuse.
    ``verified``: Google accepted it; else Google could not be asked (``reason``)."""

    key: str = field(repr=False)
    verified: bool
    reason: str


class GeminiKeyError(Exception):
    """A key that cannot be saved, or a switch that cannot be set; the text
    goes to the user."""


@dataclass(frozen=True)
class AcpKeyAuth:
    """The ACP ``authenticate`` call that signs one agent process in with a key."""

    method_id: str
    api_key: str = field(repr=False)
    env_var: str


def _scrub(text: str, key: str) -> str:
    text = text.replace(key, "***") if key else text
    return " ".join(text.split())[:_REASON_MAX]


async def check_gemini_key(key: str) -> tuple[bool | None, str]:
    """Ask Google whether the key works: ``GET /v1beta/models`` is free.

    True when it does; False with Google's reason when Google refuses it;
    None with a reason when Google could not be asked (no network, a server
    error, a rate limit): the first message then checks the key.
    """
    base = (os.environ.get(GEMINI_BASE_URL_ENV) or "").strip() or GEMINI_BASE_URL
    url = base.rstrip("/") + "/v1beta/models"
    try:
        async with httpx.AsyncClient(
            verify=ssl.create_default_context(cafile=certifi.where()),
            trust_env=True,
            timeout=CHECK_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            response = await client.get(url, params={"pageSize": 1}, headers={"x-goog-api-key": key})
    except httpx.HTTPError as exc:
        logger.info("antigravity_key.check_unreachable: %s", type(exc).__name__)
        return None, "Google could not be reached"
    if response.status_code == 200:
        return True, ""
    if response.status_code in (400, 401, 403):
        try:
            error = response.json().get("error") or {}
            reason = str(error.get("message") or "")
        except (ValueError, AttributeError):
            reason = ""
        logger.info("antigravity_key.check_refused status=%s", response.status_code)
        return False, _scrub(reason, key) or f"Google refused the key (HTTP {response.status_code})."
    logger.info("antigravity_key.check_inconclusive status=%s", response.status_code)
    return None, f"Google answered HTTP {response.status_code}"


async def fake_check_gemini_key(key: str) -> tuple[bool | None, str]:
    """Test mode: the key ``bad`` is refused, any other works."""
    if key == "bad":
        return False, "API key not valid. Please pass a valid API key. (fake)"
    return True, ""


class AntigravityKeyStore:
    """The saved key and where it is used.

    The key lives in ``<state dir>/antigravity-gemini-key`` (mode ``0600``);
    the switches in ``agent_settings.json`` (``antigravity_use_for``), which
    holds no secret. Every read goes to disk, so a change applies to the next
    session that starts. Listeners run after every change.
    """

    def __init__(
        self, state_dir: Path, settings_file: Path, *, check: KeyCheck = check_gemini_key
    ) -> None:
        self._key_file = state_dir / KEY_FILE_NAME
        self._key_settings_file = state_dir / KEY_SETTINGS_FILE_NAME
        self._settings_file = settings_file
        self._check = check
        self._listeners: list[Callable[[], None]] = []

    def subscribe(self, listener: Callable[[], None]) -> None:
        self._listeners.append(listener)

    def key(self) -> str | None:
        try:
            key = self._key_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except OSError as exc:
            logger.warning("antigravity_key.unreadable: %s", type(exc).__name__)
            return None
        return key or None

    @property
    def key_saved(self) -> bool:
        return self.key() is not None

    def use_for(self) -> tuple[AntigravityKeyUse, ...]:
        """The switches that are on; none while no key is saved."""
        if not self.key_saved:
            return ()
        raw = load_settings(self._settings_file).get(USE_FOR_SETTING)
        chosen = set(raw) if isinstance(raw, list) else set()
        return tuple(use for use in KEY_USES if use in chosen)

    def key_for(self, use: str) -> str | None:
        """The key, when the switch ``use`` is on."""
        key = self.key()
        if key is None or use not in self.use_for():
            return None
        return key

    def acp_auth(self, use: str) -> AcpKeyAuth | None:
        key = self.key_for(use)
        if key is None:
            return None
        return AcpKeyAuth(GEMINI_AUTH_METHOD, key, GEMINI_KEY_ENV)

    def key_settings_path(self) -> str:
        """The ``--settings`` file that makes agy use the key; written when missing."""
        content = json.dumps(KEY_SETTINGS) + "\n"
        path = self._key_settings_file
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            current = None
        if current != content:
            atomic_write(path, content)
        return str(path)

    def key_env(self, base: dict[str, str], use: str) -> tuple[dict[str, str], str] | None:
        """``base`` with the key and the settings path for agy's ``--settings``,
        when the switch ``use`` is on."""
        key = self.key_for(use)
        if key is None:
            return None
        return {**base, GEMINI_KEY_ENV: key}, self.key_settings_path()

    async def save_key(self, value: str, *, turn_on: Iterable[str] = ()) -> str | None:
        """Check the key with Google and save it, then turn on ``turn_on``.

        Raises :class:`GeminiKeyError` when the key is malformed or Google
        refuses it. Returns a note for the user when Google could not be asked.
        """
        checked = await self.check_key(value)
        return self.commit_key(checked, turn_on=turn_on)

    async def check_key(self, value: str) -> CheckedKey:
        """The network half of :meth:`save_key`: no file changes, so callers
        can run it outside their own locks."""
        key = value.strip() if isinstance(value, str) else ""
        if not key:
            raise GeminiKeyError("Enter the key first.")
        if len(key) > KEY_MAX or not _KEY_SHAPE.match(key):
            raise GeminiKeyError("A Gemini API key is one word of letters, digits and dashes.")
        ok, reason = await self._check(key)
        if ok is False:
            raise GeminiKeyError(f"Google refused the key: {reason}")
        return CheckedKey(key, ok is True, reason)

    def commit_key(self, checked: CheckedKey, *, turn_on: Iterable[str] = ()) -> str | None:
        """Save a key that :meth:`check_key` passed; returns the note for the user."""
        key = checked.key
        ok = checked.verified
        try:
            atomic_write(self._key_file, key + "\n", mode=0o600)
        except OSError as exc:
            raise GeminiKeyError(f"Cannot save the key: {exc.strerror or exc}") from exc
        if sys.platform == "win32":
            # chmod does not stop other users there; the folder's ACL would.
            restrict_perms(self._key_file)
        uses = [use for use in turn_on if use in KEY_USES]
        if uses:
            self._write_uses(set(self.use_for()) | set(uses))
        logger.info("antigravity_key.saved checked=%s uses=%s", ok, ",".join(self.use_for()))
        self._notify()
        if not ok:
            return (
                f"{checked.reason}, so the key was saved without a check. "
                "Your first message checks it."
            )
        return None

    def remove_key(self) -> None:
        """Remove the key and turn every switch off."""
        # Switches first: a key saved later must not bring old switches back.
        self._write_uses(set())
        try:
            self._key_file.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise GeminiKeyError(f"Cannot remove the key: {exc.strerror or exc}") from exc
        logger.info("antigravity_key.removed")
        self._notify()

    def set_use_for(self, uses: Iterable[str]) -> None:
        chosen = set(uses)
        unknown = chosen - set(KEY_USES)
        if unknown:
            raise GeminiKeyError(f"Unknown use: {', '.join(sorted(unknown))}")
        if chosen and not self.key_saved:
            raise GeminiKeyError("Save a Gemini API key first.")
        self._write_uses(chosen)
        logger.info("antigravity_key.use_for uses=%s", ",".join(self.use_for()))
        self._notify()

    def turn_off(self, use: str) -> None:
        current = set(self.use_for())
        if use not in current:
            return
        self._write_uses(current - {use})
        logger.info("antigravity_key.use_for uses=%s", ",".join(self.use_for()))
        self._notify()

    def _write_uses(self, uses: Iterable[str]) -> None:
        # Kept with the other agent settings: one key, the others untouched.
        chosen = set(uses)
        try:
            save_setting(self._settings_file, USE_FOR_SETTING, [u for u in KEY_USES if u in chosen])
        except OSError as exc:
            raise GeminiKeyError(f"Cannot write agent settings: {exc.strerror or exc}") from exc

    def _notify(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                logger.exception("antigravity_key.listener_failed")
