"""Pydantic wire models of ``/api/agent/settings``.

Every key is always emitted (nulls included). ``keep_awake.state`` is an
open vocabulary: clients read a value they do not know as "not active" and
show ``message``.
"""
from __future__ import annotations

from pydantic import BaseModel, Field, SecretStr

from mobaide.core.antigravity_auth import AntigravityKeyUse

# Advertised as ``capabilities.agent_settings`` on ``GET /api/version`` (both
# transports): the settings this agent build stores and applies. Whether
# this computer can actually stay awake is in ``keep_awake.state``.
AGENT_SETTINGS_CAPABILITIES: dict[str, object] = {
    "keep_awake": True,
    "antigravity_key": True,
    "previews": True,
    "previews_strict": True,
    "continue_interrupted_chats": True,
}


class KeepAwakeStatus(BaseModel):
    """Whether the agent keeps this computer from idle-sleeping.

    ``enabled`` is the stored choice. ``state``: ``off`` (the choice is
    off), ``active`` (the computer stays awake now; ``message`` is a note on
    how, or null), ``failed`` (on, but the OS refused; ``message`` says why)
    or ``unsupported`` (this computer has no way to stay awake, whatever the
    choice; ``message`` says why).
    """

    enabled: bool
    state: str
    message: str | None


class AntigravityKeyStatus(BaseModel):
    """The optional Gemini API key for Antigravity. The key itself never
    leaves the agent. ``use_for`` lists the switches that are on (``chat``,
    ``terminal``, ``auto_scan``, ``voice_cleanup``); it is empty while no key
    is saved, and empty by default."""

    key_saved: bool
    use_for: list[AntigravityKeyUse]


class PreviewsSettingsStatus(BaseModel):
    """The "Allow previews" switch, with the value of the current mode. In
    compatible mode it is on by default: each grant still needs an explicit
    user action for its port. In strict mode it is off until the user accepts
    that preview pages are not end-to-end encrypted."""

    allowed: bool


class ContinueInterruptedChatsStatus(BaseModel):
    """The "Continue interrupted chats after a restart" switch. Off by default:
    a continue uses tokens, and a command that was cut can run again."""

    enabled: bool


class AgentSettingsResponse(BaseModel):
    """``GET /api/agent/settings``, every settings write, and the
    ``agent_settings.changed`` event payload. ``antigravity`` is null on
    an agent without the key store, ``previews`` on an agent without
    dev-server previews, ``continue_interrupted_chats`` on an agent that does
    not reopen chats (``RESTORE_CHAT_SESSIONS=false``)."""

    keep_awake: KeepAwakeStatus
    antigravity: AntigravityKeyStatus | None = None
    previews: PreviewsSettingsStatus | None = None
    continue_interrupted_chats: ContinueInterruptedChatsStatus | None = None


class AntigravityKeyRequest(BaseModel):
    """``PUT /api/agent/settings/antigravity_key``: save or replace the
    Gemini API key. Google checks it first; the switches stay as they are."""

    api_key: SecretStr = Field(min_length=1, max_length=512)


class AntigravityUseForRequest(BaseModel):
    """``PUT /api/agent/settings/antigravity_use_for``: the switches to turn
    on; every other one turns off. A non-empty list needs a saved key."""

    use_for: list[AntigravityKeyUse]


class AntigravityKeySaveResponse(AgentSettingsResponse):
    """The settings after a key was saved, and a note for the user (Google
    could not check the key) or null."""

    note: str | None = None


class PreviewsSettingsRequest(BaseModel):
    """``PUT /api/agent/settings/previews``: allow dev-server previews on this
    computer, or turn them off and close every open preview. In strict mode,
    ``allowed: true`` needs ``accept_unencrypted: true``: the user accepts that
    preview pages pass the relay without end-to-end encryption."""

    allowed: bool = Field(strict=True)
    accept_unencrypted: bool = Field(default=False, strict=True)


class ContinueInterruptedChatsRequest(BaseModel):
    """``PUT /api/agent/settings/continue_interrupted_chats``: after a short
    restart of the agent, a chat whose turn was cut sends one message to
    continue it, or waits for the user."""

    enabled: bool = Field(strict=True)


class KeepAwakeSettingsRequest(BaseModel):
    """``PUT /api/agent/settings/keep_awake``: keep this computer awake, or
    let it sleep again, for every client of this agent."""

    enabled: bool = Field(strict=True)
