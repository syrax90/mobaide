package com.mobaide.app.data.events

import com.mobaide.app.data.network.dto.AgentSettingsResponse
import com.mobaide.app.data.network.dto.AutoScanInstanceDto
import com.mobaide.app.data.network.dto.AutoScanListResponse
import com.mobaide.app.data.network.dto.CustomAgentTypesResponse
import com.mobaide.app.data.network.dto.GitJobResponse
import com.mobaide.app.data.network.dto.PreviewsChangedPayload
import com.mobaide.app.data.network.dto.VoiceStatusResponse
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long

/**
 * The demux of the agent's `ws/events` channel: one JSON envelope in, one
 * typed [AgentEvent] out. Shared by [AgentEventBus] (the connected agent) and
 * [OtherAgentChannels] (the other online agents of the sessions panel), so both
 * read the wire the same way.
 */
object AgentEnvelopes {
    // coerceInputValues no longer touches unknown SessionKind strings in
    // sessions.changed / session.* payloads (they decode verbatim via
    // SessionKindSerializer's STRING descriptor, proto-v7); it is kept so an
    // explicit `"kind": null` still falls back to SessionResponse.kind's
    // default instead of throwing and dropping the whole event.
    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true }

    /**
     * The event in [text], or null when it is no envelope or its payload does
     * not decode. A type this build does not know is
     * [AgentEvent.UnknownEnvelopeType], never an error.
     */
    fun parse(text: String): AgentEvent? {
        val envelope = try {
            json.decodeFromString(AgentEventEnvelope.serializer(), text)
        } catch (_: Exception) {
            return null
        }
        // Thrown out of the collector, a non-object payload would crash the app.
        val payload = envelope.payload as? JsonObject ?: return null
        return try {
            when (envelope.type) {
                "sessions.changed" -> AgentEvent.SessionsChanged(
                    json.decodeFromJsonElement(SessionsChangedPayload.serializer(), payload).sessions
                )
                "session.updated" -> AgentEvent.SessionUpdated(
                    json.decodeFromJsonElement(SessionUpdatedPayload.serializer(), payload).session
                )
                "session.attention" -> AgentEvent.SessionAttention(
                    json.decodeFromJsonElement(SessionUpdatedPayload.serializer(), payload).session
                )
                "projects.changed" -> AgentEvent.WorkspacesChanged(
                    json.decodeFromJsonElement(WorkspacesChangedPayload.serializer(), payload).workspaces
                )
                "git.changed" -> AgentEvent.GitChanged(
                    workspaceName = payload["project_name"]?.jsonPrimitive?.contentOrNull.orEmpty(),
                    toplevel = payload["toplevel"]?.jsonPrimitive?.contentOrNull,
                    commonDir = payload["common_dir"]?.jsonPrimitive?.contentOrNull,
                )
                "git.job.progress" -> AgentEvent.GitJobProgress(
                    json.decodeFromJsonElement(GitJobResponse.serializer(), payload)
                )
                "git.job.done" -> AgentEvent.GitJobDone(
                    json.decodeFromJsonElement(GitJobResponse.serializer(), payload)
                )
                "voice.changed" -> AgentEvent.VoiceChanged(
                    json.decodeFromJsonElement(VoiceStatusResponse.serializer(), payload)
                )
                "secure_devices.changed" -> AgentEvent.SecureDevicesChanged
                "custom_agent_types.changed" -> AgentEvent.CustomAgentTypesChanged(
                    json.decodeFromJsonElement(CustomAgentTypesResponse.serializer(), payload)
                )
                "agent_settings.changed" -> AgentEvent.AgentSettingsChanged(
                    json.decodeFromJsonElement(AgentSettingsResponse.serializer(), payload)
                )
                "previews.changed" -> AgentEvent.PreviewsChanged(
                    json.decodeFromJsonElement(PreviewsChangedPayload.serializer(), payload)
                )
                "autoscan.status" -> AgentEvent.AutoScanStatus(
                    json.decodeFromJsonElement(AutoScanInstanceDto.serializer(), payload)
                )
                "autoscan.list.changed" -> AgentEvent.AutoScanListChanged(
                    json.decodeFromJsonElement(AutoScanListResponse.serializer(), payload)
                )
                "autoscan.event" -> {
                    val workspaceName = payload["project_name"]?.jsonPrimitive?.contentOrNull.orEmpty()
                    val evt = payload["event"] as? JsonObject
                    if (evt == null) null else {
                        val seq = evt["seq"]?.jsonPrimitive?.long ?: 0L
                        val ts = evt["ts"]?.jsonPrimitive?.contentOrNull.orEmpty()
                        val type = evt["type"]?.jsonPrimitive?.contentOrNull.orEmpty()
                        val pl = evt["payload"] as? JsonObject ?: JsonObject(emptyMap())
                        AgentEvent.AutoScanEvent(
                            workspaceName = workspaceName,
                            seq = seq,
                            ts = ts,
                            payload = ScanPayloadParser.parse(type, pl),
                        )
                    }
                }
                else -> AgentEvent.UnknownEnvelopeType(envelope.type, text)
            }
        } catch (_: Exception) {
            null
        }
    }
}
