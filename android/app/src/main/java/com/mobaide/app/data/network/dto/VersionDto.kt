package com.mobaide.app.data.network.dto

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * Wire shape returned by ``GET /api/version`` on both ``central_server`` and
 * ``mobaide_agent``. ``latest_agent_version`` is populated only on the
 * central_server side (the agent returns ``null``) and drives the
 * "agent outdated" banner. The signed manifest body itself is delivered to
 * the agent inline over the relay WebSocket (``agent_manifest_update``
 * control frame) and is never carried in this REST response.
 */
@Serializable
data class VersionInfoResponse(
    val name: String,
    val server_version: String,
    val protocol_versions: List<Int>,
    val min_client_version: Int,
    val capabilities: JsonObject = JsonObject(emptyMap()),
    val latest_agent_version: String? = null,
)

/**
 * Per-CLI availability parsed from the agent's `capabilities.cli.<id>.available`
 * flag (e.g. `cliAvailable("claude")` / `cliAvailable("codex")`). Returns `null`
 * when the key is absent — an older agent that predates this field, or any
 * unexpected shape — so callers can treat "unknown" as optimistically available
 * rather than disabling a mode whose CLI is in fact installed. The loose
 * `JsonObject` walk (not strict typed decoding) keeps an old agent's
 * `capabilities: {}` and any future sibling keys from ever throwing here.
 */
fun VersionInfoResponse.cliAvailable(cliId: String): Boolean? = runCatching {
    capabilities["cli"]?.jsonObject
        ?.get(cliId)?.jsonObject
        ?.get("available")?.jsonPrimitive?.booleanOrNull
}.getOrNull()

/**
 * Whether the agent's `capabilities.cli` map names [cliId] at all. `false` only
 * when the map is present, non-empty and lacks the key — an agent that predates
 * that CLI and would open a plain shell for it. A missing or empty map (an
 * agent that predates the whole field) reads as `true`, [cliAvailable]'s
 * "unknown is enabled" rule.
 */
fun VersionInfoResponse.cliKnown(cliId: String): Boolean = runCatching {
    capabilities["cli"]?.jsonObject?.let { it.isEmpty() || cliId in it }
}.getOrNull() ?: true

/**
 * Per-CLI model list parsed from the agent's `capabilities.cli.<id>.models`
 * array (populated by the agent's startup enumeration probe, e.g. `agy models`).
 * Returns `null` when the key is absent — an older agent, a CLI without
 * enumeration (Claude), or a failed probe — so callers fall back to their
 * hardcoded model constants. Same loose, never-throwing walk as [cliAvailable].
 */
fun VersionInfoResponse.cliModels(cliId: String): List<String>? = runCatching {
    capabilities["cli"]?.jsonObject
        ?.get(cliId)?.jsonObject
        ?.get("models")?.jsonArray
        ?.mapNotNull { it.jsonPrimitive.contentOrNull }
}.getOrNull()

/**
 * Whether the agent's startup model enumeration was still running when this
 * response was built (`capabilities.cli.<id>.models_pending`). The absence of
 * `models`/`model_details` is then provisional, not authoritative: callers
 * keep persisted catalog selections instead of reconciling them away, and may
 * re-probe. Absent key (old agents, finished warmup) or any unreadable shape
 * reads as `false`. Same loose, never-throwing walk as [cliAvailable].
 */
fun VersionInfoResponse.cliModelsPending(cliId: String): Boolean = runCatching {
    capabilities["cli"]?.jsonObject
        ?.get(cliId)?.jsonObject
        ?.get("models_pending")?.jsonPrimitive?.booleanOrNull
}.getOrNull() == true

/**
 * Whether the agent advertises the launch option [key] for [cliId]
 * (`capabilities.cli.<id>.<key>`, such as Codex `auto_review`). Only an
 * explicit JSON `true` counts: an older agent drops an option field it does
 * not know, so the client must not offer it there.
 */
fun VersionInfoResponse.cliFeature(cliId: String, key: String): Boolean = runCatching {
    capabilities["cli"]?.jsonObject
        ?.get(cliId)?.jsonObject
        ?.get(key)?.jsonPrimitive
        ?.let { !it.isString && it.booleanOrNull == true }
}.getOrNull() == true

/**
 * One entry of `capabilities.cli.<id>.model_details`: the reasoning efforts a
 * model supports and (when the catalog names one) its default effort. Plain
 * data class, not `@Serializable` — it is only ever built by the loose walk in
 * [cliModelDetails], never decoded directly off the wire.
 */
data class CliModelDetail(
    val id: String,
    val efforts: List<String>,
    val defaultEffort: String?,
)

/**
 * Per-CLI, per-model reasoning-effort sets parsed from the agent's
 * `capabilities.cli.<id>.model_details` array (today only Codex populates it,
 * from `codex debug models`). Entries without a usable id or with no efforts
 * are dropped; returns `null` when nothing usable remains — an older agent or a
 * failed probe — so callers fall back to their hardcoded effort constants.
 * Same loose, never-throwing walk as [cliAvailable].
 */
fun VersionInfoResponse.cliModelDetails(cliId: String): List<CliModelDetail>? = runCatching {
    capabilities["cli"]?.jsonObject
        ?.get(cliId)?.jsonObject
        ?.get("model_details")?.jsonArray
        ?.mapNotNull { element ->
            runCatching {
                val detail = element.jsonObject
                val id = detail["id"]?.jsonPrimitive?.contentOrNull
                    ?.takeIf { it.isNotBlank() } ?: return@runCatching null
                val efforts = detail["efforts"]?.jsonArray
                    ?.mapNotNull { it.jsonPrimitive.contentOrNull?.takeIf(String::isNotBlank) }
                    ?.takeIf { it.isNotEmpty() } ?: return@runCatching null
                CliModelDetail(
                    id = id,
                    efforts = efforts,
                    defaultEffort = detail["default_effort"]?.jsonPrimitive?.contentOrNull
                        ?.takeIf { it.isNotBlank() },
                )
            }.getOrNull()
        }
        ?.takeIf { it.isNotEmpty() }
}.getOrNull()

/**
 * Whether the agent advertises `capabilities.git.<key>` as `true`. The opposite
 * default from [cliAvailable]: a mutating git control is shown only on an
 * explicit `true`, so an older agent (or an unreadable probe) keeps the
 * Changes viewer read-only rather than offering a Stage that would 404.
 */
fun VersionInfoResponse.gitCapability(key: String): Boolean = runCatching {
    capabilities["git"]?.jsonObject
        ?.get(key)?.jsonPrimitive
        // A JSON boolean only: `booleanOrNull` would also read the string
        // "true", which web and iOS reject.
        ?.let { !it.isString && it.booleanOrNull == true }
}.getOrNull() == true

/** `capabilities.voice`: what dictation needs to know before it starts. */
data class VoiceCapability(
    val sampleRate: Int,
    val maxSeconds: Int,
    val maxChunkBytes: Int,
    /** `cleanup`: `POST /api/voice/cleanup` exists (explicit JSON `true` only). */
    val cleanup: Boolean = false,
    /**
     * `cleanup_kinds`: the session kinds the agent cleans up for. Empty
     * without [cleanup]; `["claude"]` from an agent that predates the key.
     */
    val cleanupKinds: List<String> = emptyList(),
)

/**
 * The agent's voice input limits, or null when it does not offer voice. The
 * key is present whatever the install state (`GET /api/voice/status` tells
 * that), so null means an agent too old for voice: the mic stays hidden.
 */
fun VersionInfoResponse.voiceCapability(): VoiceCapability? = runCatching {
    val voice = capabilities["voice"]?.jsonObject ?: return@runCatching null
    val dictation = voice["dictation"]?.jsonPrimitive ?: return@runCatching null
    if (dictation.isString || dictation.booleanOrNull != true) return@runCatching null
    fun positive(key: String): Int? =
        voice[key]?.jsonPrimitive?.takeIf { !it.isString }?.intOrNull?.takeIf { it > 0 }
    // A malformed key must not cost the whole capability.
    val cleanup = (voice["cleanup"] as? JsonPrimitive)?.let { !it.isString && it.booleanOrNull == true } == true
    VoiceCapability(
        sampleRate = positive("sample_rate") ?: return@runCatching null,
        maxSeconds = positive("max_seconds") ?: return@runCatching null,
        maxChunkBytes = positive("max_chunk_bytes") ?: return@runCatching null,
        cleanup = cleanup,
        cleanupKinds = if (cleanup) {
            (voice["cleanup_kinds"] as? JsonArray)
                ?.mapNotNull { kind -> (kind as? JsonPrimitive)?.takeIf { it.isString }?.content }
                ?: listOf("claude")
        } else {
            emptyList()
        },
    )
}.getOrNull()

/**
 * `capabilities.agent_settings.keep_awake`: the agent can keep its computer
 * awake (`/api/agent/settings`). Explicit JSON `true` only.
 */
fun VersionInfoResponse.keepAwakeCapability(): Boolean = agentSettingsCapability("keep_awake")

/**
 * `capabilities.agent_settings.antigravity_key` and an available `antigravity`
 * CLI: the agent can hold a Gemini API key for Antigravity.
 */
fun VersionInfoResponse.antigravityKeyCapability(): Boolean =
    agentSettingsCapability("antigravity_key") && cliAvailable("antigravity") == true

private fun VersionInfoResponse.agentSettingsCapability(key: String): Boolean = runCatching {
    capabilities["agent_settings"]?.jsonObject
        ?.get(key)?.jsonPrimitive
        ?.let { !it.isString && it.booleanOrNull == true }
}.getOrNull() == true

/** `capabilities.agent_settings.previews`: the agent has the "Allow previews" switch. */
fun VersionInfoResponse.previewsSettingCapability(): Boolean = agentSettingsCapability("previews")

/** `capabilities.agent_settings.previews_strict`: the user can allow previews in strict mode. */
fun VersionInfoResponse.previewsStrictCapability(): Boolean = agentSettingsCapability("previews_strict")

/** `capabilities.agent_settings.continue_interrupted_chats`: the agent has that switch. */
fun VersionInfoResponse.continueInterruptedChatsCapability(): Boolean =
    agentSettingsCapability("continue_interrupted_chats")

/**
 * `capabilities.preview`: on an agent, `/api/previews` exists; on the relay,
 * the launch route and the preview hosts are on. Explicit JSON `true` only.
 */
fun VersionInfoResponse.previewCapability(): Boolean = runCatching {
    (capabilities["preview"] as? JsonPrimitive)?.let { !it.isString && it.booleanOrNull == true }
}.getOrNull() == true

/**
 * `capabilities.custom_agent_types.local`: the agent keeps its own custom
 * agent types (`/api/custom-agent-types`). Explicit JSON `true` only; any
 * other agent uses the account list of the relay.
 */
fun VersionInfoResponse.customAgentTypesLocal(): Boolean = runCatching {
    (capabilities["custom_agent_types"] as? JsonObject)
        ?.get("local")?.jsonPrimitive
        ?.let { !it.isString && it.booleanOrNull == true }
}.getOrNull() == true

/** `capabilities.fs.<key>`, with [gitCapability]'s explicit-JSON-`true` rule. */
fun VersionInfoResponse.fsCapability(key: String): Boolean = runCatching {
    capabilities["fs"]?.jsonObject
        ?.get(key)?.jsonPrimitive
        ?.let { !it.isString && it.booleanOrNull == true }
}.getOrNull() == true

/** What `capabilities.chat` says about one agent kind. */
sealed interface ChatSupport {
    /**
     * The kind can start in the chat UI; [resume] = it can list and continue stored
     * sessions; [live] = those sessions stay in sync with the agent's own apps on the PC;
     * [codeMode] = its chat honours the `code_mode` launch option;
     * [richAnswers] = it can lend a new session the card tool (`rich_answers`).
     */
    data class Available(
        val resume: Boolean,
        val live: Boolean = false,
        val codeMode: Boolean = false,
        val richAnswers: Boolean = false,
    ) : ChatSupport

    /** `capabilities.chat` is missing: an agent that predates chat sessions. */
    data object AgentOutdated : ChatSupport

    /** The agent knows chat sessions but cannot run this kind (no Node.js / npx). */
    data object Unavailable : ChatSupport
}

fun VersionInfoResponse.chatSupport(kind: String): ChatSupport {
    val chat = runCatching { capabilities["chat"]?.jsonObject }.getOrNull()
        ?: return ChatSupport.AgentOutdated
    val entry = runCatching { chat[kind]?.jsonObject }.getOrNull()
        ?: return ChatSupport.Unavailable
    fun flag(key: String) = runCatching {
        entry[key]?.jsonPrimitive?.let { !it.isString && it.booleanOrNull == true }
    }.getOrNull() == true
    return ChatSupport.Available(
        resume = flag("resume"),
        live = flag("live"),
        codeMode = flag("code_mode"),
        richAnswers = flag("rich_answers"),
    )
}

/**
 * The relay's kill switch for rich-answer cards (central `capabilities.rich_answers`).
 * Explicit JSON `true` only: a relay that predates the key offers no cards.
 */
fun VersionInfoResponse.richAnswersAllowed(): Boolean =
    (capabilities["rich_answers"] as? JsonPrimitive)?.let { !it.isString && it.booleanOrNull == true } == true

/**
 * `capabilities.autoscan`: the issue sources and agents Auto Scan offers, and
 * whether the GitHub setup route exists.
 */
data class AutoScanCapability(
    val sources: List<String>,
    val clis: List<String>,
    val githubSetup: Boolean,
)

/**
 * The agent's Auto Scan options, or null for an agent that predates the key:
 * it scans Linear only, runs Claude Code only and has no GitHub routes.
 */
fun VersionInfoResponse.autoScanCapability(): AutoScanCapability? = runCatching {
    val autoscan = capabilities["autoscan"] as? JsonObject ?: return@runCatching null
    fun strings(key: String): List<String> = (autoscan[key] as? JsonArray)
        ?.mapNotNull { item -> (item as? JsonPrimitive)?.takeIf { it.isString }?.content }
        .orEmpty()
    AutoScanCapability(
        sources = strings("sources"),
        clis = strings("clis"),
        githubSetup = (autoscan["github_setup"] as? JsonPrimitive)
            ?.let { !it.isString && it.booleanOrNull == true } == true,
    )
}.getOrNull()
