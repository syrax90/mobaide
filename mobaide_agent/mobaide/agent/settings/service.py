"""The agent-wide settings: stored in ``agent_settings.json``, applied at
once, and announced with ``agent_settings.changed``."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mobaide.core.antigravity_auth import AntigravityKeyStore, GeminiKeyError
from mobaide.preview.service import PreviewService

from .keep_awake import KeepAwake, detect_backend
from .store import load_settings, save_setting
from .models import (
    AgentSettingsResponse,
    AntigravityKeySaveResponse,
    AntigravityKeyStatus,
    KeepAwakeStatus,
    PreviewsSettingsStatus,
)

logger = logging.getLogger(__name__)

EVENT_TYPE = "agent_settings.changed"
SETTINGS_FILE_NAME = "agent_settings.json"
PREVIEWS_ALLOWED_KEY = "previews_allowed"


def previews_allowed(settings_file: Path) -> bool:
    """The stored "Allow previews" choice; on unless it was turned off."""
    return load_settings(settings_file).get(PREVIEWS_ALLOWED_KEY) is not False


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
    ) -> None:
        self._file = settings_file
        self._previews = previews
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
        )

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

    async def set_previews_allowed(self, allowed: bool) -> AgentSettingsResponse:
        """Store the choice and apply it now: turning it off closes every
        open preview and the preview socket."""
        previews = self._previews
        if previews is None:
            raise AgentSettingsError(404, "not_supported", "This agent cannot serve previews.")
        async with self._lock:
            try:
                save_setting(self._file, PREVIEWS_ALLOWED_KEY, allowed)
            except OSError as exc:
                raise AgentSettingsError(
                    500, "storage_error", f"Cannot write agent settings: {exc.strerror or exc}"
                ) from exc
            previews.set_allowed(allowed)
        logger.info("agent_settings.previews allowed=%s", allowed)
        self._announce()
        return self.status()

    def _announce(self) -> None:
        if self._publish is None:
            return
        try:
            self._publish(EVENT_TYPE, self.status().model_dump(mode="json"))
        except Exception:
            logger.exception("agent_settings.publish_failed")
