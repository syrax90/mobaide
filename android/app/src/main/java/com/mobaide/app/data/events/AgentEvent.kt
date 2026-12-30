package com.mobaide.app.data.events

import com.mobaide.app.data.network.dto.AgentSettingsResponse
import com.mobaide.app.data.network.dto.AutoScanInstanceDto
import com.mobaide.app.data.network.dto.AutoScanListResponse
import com.mobaide.app.data.network.dto.CustomAgentTypesResponse
import com.mobaide.app.data.network.dto.GitJobResponse
import com.mobaide.app.data.network.dto.PreviewsChangedPayload
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.TemplateDto
import com.mobaide.app.data.network.dto.VoiceStatusResponse
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

/** Wire envelope: {"type": "...", "payload": {...}}. */
@Serializable
data class AgentEventEnvelope(
    val type: String,
    val payload: JsonElement,
)

/** Represent the structured payload for an auto-scan progress event. */
sealed class ScanProgressPayload {
    data class Phase(
        val phase: String,           // scan_started | scan_completed | scan_failed | scan_stopped
        val cycleNumber: Int,
        val nextScanAt: String?,
        val issuesProcessed: Int = 0, // # of issues processed in just-completed cycle
    ) : ScanProgressPayload()

    data class Issue(
        val identifier: String,
        val title: String,
        val step: String,            // state_update | label_removal | worktree_create | session_spawn
        val status: String,          // started | ok | failed
        val error: String?,
    ) : ScanProgressPayload()

    data class Worktree(
        val identifier: String,
        val path: String,
    ) : ScanProgressPayload()

    data class Session(
        val identifier: String,
        val sessionId: String,
        val pid: Int?,
    ) : ScanProgressPayload()

    data class Log(
        val line: String,
        val level: String,
        val ansi: Boolean,
    ) : ScanProgressPayload()

    /** Unknown/forward-compatible event types fall through here. */
    data class Unknown(val type: String) : ScanProgressPayload()
}

/** Typed events emitted by [AgentEventBus] and [UserEventBus]. */
sealed class AgentEvent {
    data class SessionsChanged(val sessions: List<SessionResponse>) : AgentEvent()
    data class SessionUpdated(val session: SessionResponse) : AgentEvent()

    /** One-shot trigger (proto-v4): the session needs the user. The reason is
     *  in [SessionResponse.attention] (awaiting_permission | awaiting_os_permission
     *  | turn_finished | turn_failed | ended); ended also carries [SessionResponse.exit_reason].
     *  The foreground service turns this into a system notification. State is also
     *  mirrored on [SessionUpdated]/snapshots for clients that miss it. */
    data class SessionAttention(val session: SessionResponse) : AgentEvent()
    data class WorkspacesChanged(val workspaces: List<WorkspaceInfo>) : AgentEvent()
    data class AutoScanStatus(val instance: AutoScanInstanceDto) : AgentEvent()
    data class AutoScanListChanged(val list: AutoScanListResponse) : AgentEvent()
    data class AutoScanEvent(
        val workspaceName: String,
        val seq: Long,
        val ts: String,
        val payload: ScanProgressPayload,
    ) : AgentEvent()

    /** Server emits this after any successful git delete in a workspace so an
     *  open Git management screen can refresh reactively. [toplevel] and
     *  [commonDir] (proto-v7 additive keys) name the resolved repository root
     *  and common git dir, null when the workspace is no longer a repo, so a
     *  session running in a linked worktree — which has no workspace name — can
     *  still match the event against its own `repo.common_dir`. */
    data class GitChanged(
        val workspaceName: String,
        val toplevel: String? = null,
        val commonDir: String? = null,
    ) : AgentEvent()

    /** A running fetch / pull / push, as a whole snapshot: at most four a
     *  second per job, newest counters winning, so a dropped one costs nothing. */
    data class GitJobProgress(val job: GitJobResponse) : AgentEvent()

    /** The same job's final snapshot, once; a `git.changed` follows it. */
    data class GitJobDone(val job: GitJobResponse) : AgentEvent()

    /** The agent's whole voice input status: on every state change, throttled
     *  to two a second while a download runs, and on every connect. */
    data class VoiceChanged(val status: VoiceStatusResponse) : AgentEvent()

    /** The agent's whole settings: after every write, when keep-awake gains
     *  or loses its lock by itself, and on every connect. */
    data class AgentSettingsChanged(val settings: AgentSettingsResponse) : AgentEvent()

    /** The agent's dev-server previews: every grant, `enabled` and `reason`; after a
     *  grant opens or closes, when the state changes, and on every connect. */
    data class PreviewsChanged(val previews: PreviewsChangedPayload) : AgentEvent()

    /** The agent's device list or browser setting changed (proto-v8, secure
     *  `events` connections only). Only a trigger: the list is read again on
     *  the request channel, never taken from this event. */
    data object SecureDevicesChanged : AgentEvent()

    /** The custom agent types that the connected computer keeps itself, as a
     *  whole list: after each change, and in the snapshot of each events
     *  connection. An agent without the capability never sends it. */
    data class CustomAgentTypesChanged(val list: CustomAgentTypesResponse) : AgentEvent()

    /** Pushed by the server's user-scoped channel when any of the user's
     *  agents transitions between online and offline. */
    data class AgentStatusChanged(
        val agentId: String,
        val online: Boolean,
    ) : AgentEvent()

    /** A prompt template was created by this user (possibly on another
     *  device). Carries the full row so listeners can upsert without a
     *  follow-up REST call. */
    data class TemplateCreated(val template: TemplateDto) : AgentEvent()

    /** A prompt template was updated (PATCH or /touch). */
    data class TemplateUpdated(val template: TemplateDto) : AgentEvent()

    /** A prompt template was soft-deleted on the server. The full row is
     *  not transmitted — only an id and tombstone metadata. */
    data class TemplateDeleted(
        val templateId: String,
        val version: Int,
        val updatedAt: String,
    ) : AgentEvent()

    /** Forward-compat fall-through: an envelope arrived with a ``type`` we do
     *  not recognize. Surfaced as an event so a counter can track how often
     *  this happens — never thrown so the user never sees a connection-level
     *  error from a future-version envelope. */
    data class UnknownEnvelopeType(
        val type: String,
        val raw: String,
    ) : AgentEvent()

    /** The agent (or central_server's relay hop) reports a newer
     *  ``latest_agent_version`` than the one currently running. The UI shows
     *  a dismissible banner with an optional "Install now" CTA. */
    data class AgentOutdated(
        val currentVersion: String,
        val latestVersion: String,
    ) : AgentEvent()
}

@Serializable
data class SessionsChangedPayload(val sessions: List<SessionResponse>)

@Serializable
data class SessionUpdatedPayload(val session: SessionResponse)

@Serializable
data class WorkspacesChangedPayload(@SerialName("projects") val workspaces: List<WorkspaceInfo>)

@Serializable
data class AgentStatusChangedPayload(
    val agent_id: String,
    val online: Boolean,
    val agent_protocol_version: Int? = null,
    /** Absent from an older relay: the cached value then stays. */
    val strict_mode: Boolean? = null,
)

@Serializable
data class FirstAgentPairedPayload(
    val agent_id: String,
)

/**
 * `session.attention` on the user-events channel: a wake notice that every
 * paired computer sends and the relay reads, which stamps `agent_id` from the
 * agent's tunnel. Only these fields are read: a title, a workspace or a kind
 * that an agent in compatible mode still adds is never decoded.
 */
@Serializable
data class SessionAttentionUserEvent(
    val session_id: String,
    val reason: String,
    val agent_id: String,
    val request_id: String? = null,
    val request_tool_kind: String? = null,
)

/**
 * `session.attention_cleared` on the user-events channel: the attention a
 * `session.attention` announced is over (answered, or the session is gone).
 */
@Serializable
data class SessionAttentionClearedUserEvent(
    val session_id: String,
    val agent_id: String,
)

/**
 * An attention change of any computer, from the user-events channel. One
 * stream for both kinds keeps their order: a clear must not overtake the
 * alert it removes, nor the next alert of the same session.
 */
sealed interface AttentionUserEvent {
    val agentId: String
    val sessionId: String

    data class Raised(val event: SessionAttentionUserEvent) : AttentionUserEvent {
        override val agentId: String get() = event.agent_id
        override val sessionId: String get() = event.session_id
    }

    data class Cleared(override val agentId: String, override val sessionId: String) : AttentionUserEvent
}
