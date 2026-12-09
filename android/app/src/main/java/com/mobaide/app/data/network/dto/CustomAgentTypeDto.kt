package com.mobaide.app.data.network.dto

import kotlinx.serialization.Serializable

/**
 * Account-scoped custom AI agent type (proto-v7). [id] is 12 lowercase hex
 * chars; the session-kind wire string for this type is `"custom_" + id`.
 */
@Serializable
data class CustomAgentTypeDto(
    val id: String,
    val name: String,
    val command: String,
    val created_at: String,
    val updated_at: String,
)

@Serializable
data class CreateCustomAgentTypeRequest(
    val name: String,
    val command: String,
)

/**
 * PATCH body: omitted fields stay unchanged server-side. The encoder must
 * drop null defaults (CentralApi's Json has `encodeDefaults = false`) —
 * `{"name": null}`, blank values, and `{}` are all rejected with 422; there
 * is no empty-string-clears form (unlike shortcut rename).
 */
@Serializable
data class UpdateCustomAgentTypeRequest(
    val name: String? = null,
    val command: String? = null,
)

/**
 * The custom agent types that one computer keeps itself: the answer of the
 * agent's `GET /api/custom-agent-types` and the payload of its
 * `custom_agent_types.changed` event. [import_done] is true after the
 * one-time import of the account list ran or was skipped.
 */
@Serializable
data class CustomAgentTypesResponse(
    val types: List<CustomAgentTypeDto> = emptyList(),
    val import_done: Boolean = false,
)

/** One type of the account list that the user chose to copy to a computer. */
@Serializable
data class CustomAgentTypeImportItem(
    val id: String,
    val name: String,
    val command: String,
)

/** `POST /api/custom-agent-types/import` on the agent. An empty list skips the import. */
@Serializable
data class CustomAgentTypeImportRequest(
    val types: List<CustomAgentTypeImportItem>,
)

/** A type that the agent did not import: `exists`, `name_taken`, `limit` or `invalid`. */
@Serializable
data class CustomAgentTypeImportSkip(
    val id: String,
    val reason: String,
)

@Serializable
data class CustomAgentTypeImportResponse(
    val types: List<CustomAgentTypeDto> = emptyList(),
    val import_done: Boolean = true,
    val imported: List<String> = emptyList(),
    val skipped: List<CustomAgentTypeImportSkip> = emptyList(),
)

/** Payload of `custom_type.deleted` — the key is `id`, not `type_id`. */
@Serializable
data class CustomTypeDeletedPayload(
    val id: String,
)

/**
 * The account's order of the create-session mode picker's cards — the body of
 * `GET`/`PUT /api/session-mode-order` and of the `session_mode_order.updated`
 * push. [order] lists mode ids top to bottom (`claude`, `codex`,
 * `antigravity`, `opencode`, `copilot`, `cursor`, `junie`, `pi`, `auto_scan`, `shell`, `custom_<id>`);
 * empty means
 * the default order. [version] grows on every change, so an older snapshot is
 * dropped.
 */
@Serializable
data class SessionModeOrderDto(
    val order: List<String> = emptyList(),
    val version: Int = 0,
    val updated_at: String? = null,
)

/** PUT body: replaces the whole order. */
@Serializable
data class UpdateSessionModeOrderRequest(
    val order: List<String>,
)
