"""The agent-wide settings: stored in ``agent_settings.json``, applied at
once, and announced with ``agent_settings.changed``."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from mobaide.core.antigravity_auth import AntigravityKeyStore, GeminiKeyError
from mobaide.preview.service import PreviewService

from .keep_awake import KeepAwake, detect_backend
from .store import PreviewPermission, load_settings, save_setting
from .models import (
    AgentSettingsResponse,
    AntigravityKeySaveResponse,
    AntigravityKeyStatus,
    ContinueInterruptedChatsStatus,
    KeepAwakeStatus,
    PreviewsSettingsStatus,
)

logger = logging.getLogger(__name__)

EVENT_TYPE = "agent_settings.changed"
CONTINUE_CHATS_KEY = "continue_interrupted_chats"

# Who asks for a change: a program on this computer, an enrolled phone or
# browser on its secure request channel, or the relay in plaintext.
SettingsCaller = Literal["local", "phone", "browser", "relay"]


class AgentSettingsError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message

    def detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


class AgentSettingsService:
    def __init__(
        self,
        settings_file: Path,
        *,
        publish: Callable[[str, dict[str, Any]], None] | None = None,
        keep_awake: KeepAwake | None = None,
        antigravity_key: AntigravityKeyStore | None = None,
        previews: PreviewService | None = None,
        restores_chats: bool = False,
    ) -> None:
        self._file = settings_file
        self._restores_chats = restores_chats
        self._continue_chats = load_settings(settings_file).get(CONTINUE_CHATS_KEY) is True
        self._previews = previews
        self._preview_permission = PreviewPermission(settings_file)
        self._announced_previews = previews.allowed if previews is not None else None
        self._publish = publish
        self._keep_awake = keep_awake if keep_awake is not None else KeepAwake(*detect_backend())
        self._keep_awake.on_change = self._announce
        self._antigravity_key = antigravity_key
        if antigravity_key is not None:
            # A chat's sign-in card changes the key too.
            antigravity_key.subscribe(self._announce)
        self._lock = asyncio.Lock()
        self._starting: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Apply the stored choice: a computer kept awake before a restart
        stays awake after it."""
        try:
            async with self._lock:
                # Read under the lock: a PUT that ran first has the last word.
                if load_settings(self._file).get("keep_awake") is not True:
                    return
                await self._keep_awake.set(True)
            self._announce()
        except Exception:
            logger.exception("agent_settings.start_failed")

    async def bridge(self) -> None:
        """For an update restart, before shutdown steps that may hang: the
        restart watchdog exits hard, with no shutdown, after 60 s."""
        await self._keep_awake.bridge()

    def start_soon(self) -> None:
        """``start`` in the background, so boot never waits for an inhibitor."""
        if self._starting is None:
            self._starting = asyncio.create_task(self.start(), name="agent-settings-start")

    async def shutdown(self, *, restarting: bool = False) -> None:
        """``restarting``: the supervisor starts the agent again at once, so
        the computer stays awake across the gap."""
        starting, self._starting = self._starting, None
        if starting is not None:
            starting.cancel()
            # wait() does not raise the task's CancelledError, so a cancel
            # aimed at this shutdown still gets through.
            await asyncio.wait({starting})
        await self._keep_awake.close(bridge=restarting)

    def status(self) -> AgentSettingsResponse:
        state, message = self._keep_awake.snapshot()
        store = self._antigravity_key
        return AgentSettingsResponse(
            keep_awake=KeepAwakeStatus(
                enabled=self._keep_awake.enabled, state=state, message=message
            ),
            antigravity=(
                AntigravityKeyStatus(key_saved=store.key_saved, use_for=list(store.use_for()))
                if store is not None
                else None
            ),
            previews=(
                PreviewsSettingsStatus(allowed=self._previews.allowed)
                if self._previews is not None
                else None
            ),
            continue_interrupted_chats=(
                ContinueInterruptedChatsStatus(enabled=self._continue_chats)
                if self._restores_chats
                else None
            ),
        )

    @property
    def continues_interrupted_chats(self) -> bool:
        return self._restores_chats and self._continue_chats

    def _key_store(self) -> AntigravityKeyStore:
        if self._antigravity_key is None:
            raise AgentSettingsError(
                404, "not_supported", "This agent cannot keep a Gemini API key."
            )
        return self._antigravity_key

    async def save_antigravity_key(self, api_key: str) -> AntigravityKeySaveResponse:
        """Check the key with Google and save it; the switches stay as they are.
        The key is never echoed back."""
        store = self._key_store()
        # Google is asked outside the lock: other settings never wait for it.
        try:
            checked = await store.check_key(api_key)
        except GeminiKeyError as exc:
            raise AgentSettingsError(400, "invalid_key", str(exc)) from None
        async with self._lock:
            try:
                note = store.commit_key(checked)
            except GeminiKeyError as exc:
                raise AgentSettingsError(500, "storage_error", str(exc)) from None
        return AntigravityKeySaveResponse(**self.status().model_dump(), note=note)

    async def remove_antigravity_key(self) -> AgentSettingsResponse:
        """Remove the key; every switch turns off."""
        store = self._key_store()
        async with self._lock:
            try:
                store.remove_key()
            except GeminiKeyError as exc:
                raise AgentSettingsError(500, "storage_error", str(exc)) from None
        return self.status()

    async def set_antigravity_use_for(self, use_for: list[str]) -> AgentSettingsResponse:
        store = self._key_store()
        async with self._lock:
            if use_for and not store.key_saved:
                raise AgentSettingsError(409, "no_key", "Save a Gemini API key first.")
            try:
                store.set_use_for(use_for)
            except GeminiKeyError as exc:
                raise AgentSettingsError(500, "storage_error", str(exc)) from None
        return self.status()

    async def set_continue_interrupted_chats(self, enabled: bool) -> AgentSettingsResponse:
        if not self._restores_chats:
            raise AgentSettingsError(
                404, "not_supported", "This agent does not reopen chats after a restart."
            )
        async with self._lock:
            try:
                save_setting(self._file, CONTINUE_CHATS_KEY, enabled)
            except OSError as exc:
                raise AgentSettingsError(
                    500, "storage_error", f"Cannot write agent settings: {exc.strerror or exc}"
                ) from exc
            self._continue_chats = enabled
        logger.info("agent_settings.continue_interrupted_chats enabled=%s", enabled)
        self._announce()
        return self.status()

    async def set_keep_awake(self, enabled: bool) -> AgentSettingsResponse:
        """Store the choice for every client and apply it now, without a
        restart; a failure to apply is reported in the status, not raised."""
        async with self._lock:
            try:
                save_setting(self._file, "keep_awake", enabled)
            except OSError as exc:
                raise AgentSettingsError(
                    500, "storage_error", f"Cannot write agent settings: {exc.strerror or exc}"
                ) from exc
            await self._keep_awake.set(enabled)
        logger.info("agent_settings.keep_awake enabled=%s state=%s", enabled, self._keep_awake.snapshot()[0])
        self._announce()
        return self.status()

    async def set_previews_allowed(
        self, allowed: bool, *, caller: SettingsCaller, accept_unencrypted: bool = False
    ) -> AgentSettingsResponse:
        """Store the choice of the current mode and apply it now: turning it off
        closes every open preview and the preview socket.

        In strict mode, turning it on is a consent to pages that pass the relay
        without end-to-end encryption, so the caller must name it."""
        previews = self._previews
        if previews is None:
            raise AgentSettingsError(404, "not_supported", "This agent cannot serve previews.")
        async with self._lock:
            # Read once: nothing waits between this check and the write.
            strict = previews.strict
            if strict and allowed:
                self._require_consent(caller, accept_unencrypted)
            try:
                self._preview_permission.store(allowed, strict=strict)
            except OSError as exc:
                raise AgentSettingsError(
                    500, "storage_error", f"Cannot write agent settings: {exc.strerror or exc}"
                ) from exc
            previews.settle()
        logger.info(
            "agent_settings.previews allowed=%s strict=%s caller=%s", allowed, strict, caller
        )
        self._announce()
        return self.status()

    @staticmethod
    def _require_consent(caller: SettingsCaller, accept_unencrypted: bool) -> None:
        if caller == "relay":
            raise AgentSettingsError(
                403,
                "secure_channel_required",
                "Allow previews from a phone that is enrolled with this computer.",
            )
        if caller == "browser":
            # The relay operator serves the web client's code, and the consent
            # would outlive the browser setting.
            raise AgentSettingsError(
                403,
                "browsers_cannot_weaken",
                "A browser cannot allow previews on a computer in strict mode. Use an "
                "enrolled phone, or run 'mobaide-agent previews allow' on the computer.",
            )
        if not accept_unencrypted:
            raise AgentSettingsError(
                409,
                "unencrypted_consent_required",
                "Preview pages are not end-to-end encrypted, and this computer is in strict "
                "mode. Send accept_unencrypted: true to allow them.",
            )

    def refresh_previews(self) -> None:
        """Apply a choice that changed outside this service: another mode, or
        ``mobaide-agent previews`` at the computer."""
        previews = self._previews
        if previews is None:
            return
        previews.settle()
        if previews.allowed != self._announced_previews:
            self._announce()

    def _announce(self) -> None:
        if self._previews is not None:
            self._announced_previews = self._previews.allowed
        if self._publish is None:
            return
        try:
            self._publish(EVENT_TYPE, self.status().model_dump(mode="json"))
        except Exception:
            logger.exception("agent_settings.publish_failed")
