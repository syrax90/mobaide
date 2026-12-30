package com.mobaide.app.data.network.dto

import kotlinx.serialization.Serializable

/**
 * Dev-server previews (PROTOCOL.md "Dev-server preview"), pinned by
 * `tests/protocol_fixtures/dto/agent/Preview*.json`, `CreatePreviewRequest.json`
 * and `dto/central/PreviewLaunch*.json`.
 */
@Serializable
data class PreviewGrant(
    val id: String,
    val port: Int,
    val session_id: String? = null,
    val created_at: String,
    val last_used_at: String? = null,
    val expires_at: String,
)

/** A port that a process of the session listens on: a hint, never a grant. */
@Serializable
data class PreviewCandidate(
    val port: Int,
    val process_name: String,
    val session_id: String,
)

/**
 * `GET /api/previews`: every open grant of the agent, and the port hints of
 * the session that the query names. [reason] is an open vocabulary: an
 * unknown value still means "off".
 */
@Serializable
data class PreviewsResponse(
    val enabled: Boolean,
    val reason: String? = null,
    val grants: List<PreviewGrant> = emptyList(),
    val candidates: List<PreviewCandidate> = emptyList(),
) {
    companion object {
        const val REASON_STRICT_MODE = "strict_mode"
        const val REASON_PREVIEWS_OFF = "previews_off"
        const val REASON_RELAY_UNSUPPORTED = "relay_unsupported"
    }
}

/** The `previews.changed` event: after a grant opens or closes, and when `enabled` or `reason` changes. */
@Serializable
data class PreviewsChangedPayload(
    val enabled: Boolean,
    val reason: String? = null,
    val grants: List<PreviewGrant> = emptyList(),
)

/** `POST /api/previews`: opens a grant for [port], or answers the one that is open. */
@Serializable
data class CreatePreviewRequest(
    val port: Int,
    val session_id: String? = null,
)

/** The "Allow previews" switch inside [AgentSettingsResponse]. */
@Serializable
data class PreviewsSettings(
    val allowed: Boolean,
)

/**
 * `PUT /api/agent/settings/previews`; answers the full [AgentSettingsResponse].
 * In strict mode the agent refuses to allow previews without
 * [accept_unencrypted]: the user has seen that they are not end-to-end encrypted.
 */
@Serializable
data class PreviewsSettingsRequest(
    val allowed: Boolean,
    val accept_unencrypted: Boolean = false,
)

/** The relay's `POST /api/preview/agents/{agent}/grants/{grant}/launch`; null [path] opens `/`. */
@Serializable
data class PreviewLaunchRequest(
    val path: String? = null,
)

/** A one-time launch link: it works once, within [expires_in] seconds. Never stored or logged. */
@Serializable
data class PreviewLaunchResponse(
    val url: String,
    val expires_in: Int,
) {
    override fun toString() = "PreviewLaunchResponse(url=<redacted>, expires_in=$expires_in)"
}
