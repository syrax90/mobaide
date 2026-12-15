package com.mobaide.app.data.network.dto

import kotlinx.serialization.Serializable

/**
 * The agent's own settings (PROTOCOL.md "keep the computer awake"), pinned by
 * `tests/protocol_fixtures/dto/agent/AgentSettingsResponse.json`. `state` is
 * an open vocabulary: a value this client does not know reads as "not active".
 */
@Serializable
data class KeepAwakeStatus(
    val enabled: Boolean,
    val state: String,
    val message: String? = null,
) {
    companion object {
        const val STATE_OFF = "off"
        const val STATE_ACTIVE = "active"
        const val STATE_FAILED = "failed"
        const val STATE_UNSUPPORTED = "unsupported"
    }
}

/**
 * The Gemini API key for Antigravity. The key itself never reaches a client. [use_for] is an open vocabulary: a value
 * this client does not know is kept and sent back, never shown.
 */
@Serializable
data class AntigravityKeySettings(
    val key_saved: Boolean,
    val use_for: List<String> = emptyList(),
) {
    companion object {
        const val USE_CHAT = "chat"
        const val USE_TERMINAL = "terminal"
        const val USE_AUTO_SCAN = "auto_scan"
        const val USE_VOICE_CLEANUP = "voice_cleanup"
    }
}

/**
 * `GET /api/agent/settings`, every settings write, and the `agent_settings.changed` payload.
 * [antigravity] is null on an agent without the key store, or one that predates it; [previews]
 * on an agent without dev-server previews.
 */
@Serializable
data class AgentSettingsResponse(
    val keep_awake: KeepAwakeStatus,
    val antigravity: AntigravityKeySettings? = null,
    val previews: PreviewsSettings? = null,
)

/** `PUT /api/agent/settings/antigravity_key`: the settings, plus a [note] when the key was saved unchecked. */
@Serializable
data class AntigravityKeySaveResponse(
    val keep_awake: KeepAwakeStatus,
    val antigravity: AntigravityKeySettings? = null,
    val previews: PreviewsSettings? = null,
    val note: String? = null,
) {
    fun settings() = AgentSettingsResponse(keep_awake = keep_awake, antigravity = antigravity, previews = previews)
}

/** The `PUT /api/agent/settings/antigravity_key` body. Not a data class: its `toString` must not print the key. */
@Serializable
class AntigravityKeyRequest(
    val api_key: String,
) {
    override fun toString() = "AntigravityKeyRequest(api_key=<redacted>)"
}

/** `PUT /api/agent/settings/antigravity_use_for`: the full set of switches that are on. */
@Serializable
data class AntigravityUseForRequest(
    val use_for: List<String>,
)

/** `PUT /api/agent/settings/keep_awake`; answers the full [AgentSettingsResponse]. */
@Serializable
data class KeepAwakeSettingsRequest(
    val enabled: Boolean,
)
