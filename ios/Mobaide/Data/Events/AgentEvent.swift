import Foundation

/// Mirror of Android `AgentEvent`: typed events demuxed from the
/// `{type, payload}` envelopes of the event WebSocket channels.
enum AgentEvent: Equatable, Sendable {
    case sessionsChanged([SessionResponse])
    case sessionUpdated(SessionResponse)
    /// One-shot "needs user" trigger; the reason lives in
    /// `SessionResponse.attention`.
    case sessionAttention(SessionResponse)
    case workspacesChanged([WorkspaceInfo])
    /// `toplevel` / `common_dir` (proto-v7 additive keys) let a session match
    /// a push by repository even when it has no `project_name`.
    case gitChanged(workspaceName: String, toplevel: String? = nil, commonDir: String? = nil)
    /// A running fetch / pull / push as a whole snapshot: at most four a second
    /// per job, newest counters winning, so a dropped one costs nothing.
    case gitJobProgress(GitJobResponse)
    /// The same job's final snapshot, once; a `git.changed` follows it.
    case gitJobDone(GitJobResponse)
    /// The agent's whole voice input status: on every state change, throttled
    /// to two a second while a download runs, and on every connect.
    case voiceChanged(VoiceStatusResponse)
    /// The agent's whole settings: after every write, when keep-awake gains
    /// or loses its lock by itself, and on every connect.
    case agentSettingsChanged(AgentSettingsResponse)
    /// The agent's dev-server previews: every grant, `enabled` and `reason`;
    /// after a grant opens or closes, when the state changes, and on every connect.
    case previewsChanged(PreviewsChangedPayload)
    case autoScanStatus(AutoScanInstanceDto)
    case autoScanListChanged(AutoScanListResponse)
    case autoScanEvent(workspaceName: String, seq: Int64, ts: String, payload: ScanProgressPayload)
    case agentStatusChanged(agentId: String, online: Bool)
    case templateCreated(TemplateDto)
    case templateUpdated(TemplateDto)
    case templateDeleted(templateId: String)
    case agentOutdated
    /// The agent's device list, browser setting or mode changed. It comes only
    /// on a secure events connection; the receiver reads the list again on the
    /// request channel.
    case secureDevicesChanged
    /// The whole list of the agent's own custom agent types, after each change
    /// and in the snapshot of each events connection. Only an agent with
    /// `capabilities.custom_agent_types.local` sends it.
    case customAgentTypesChanged(CustomAgentTypesResponse)
    case unknownEnvelopeType(type: String, raw: String)
}

/// Mirror of Android `ScanProgressPayload`: inner autoscan progress event
/// payloads. Only the shape lands in this issue — `ScanPayloadParser`
/// stays a stub until iOS-07.
enum ScanProgressPayload: Equatable, Sendable {
    /// `phase` ∈ scan_started | scan_completed | scan_failed | scan_stopped (free-form on the wire).
    case phase(phase: String, cycleNumber: Int, nextScanAt: String?, issuesProcessed: Int)
    /// `step` ∈ state_update | label_removal | worktree_create | session_spawn;
    /// `status` ∈ started | ok | failed (free-form on the wire).
    case issue(identifier: String, title: String, step: String, status: String, error: String?)
    case worktree(identifier: String, path: String)
    case session(identifier: String, sessionId: String, pid: Int?)
    case log(line: String, level: String, ansi: Bool)
    case unknown(type: String)
}

struct SessionsChangedPayload: Codable, Equatable, Sendable {
    let sessions: [SessionResponse]
}

struct SessionUpdatedPayload: Codable, Equatable, Sendable {
    let session: SessionResponse
}

struct WorkspacesChangedPayload: Codable, Equatable, Sendable {
    let workspaces: [WorkspaceInfo]

    private enum CodingKeys: String, CodingKey {
        case workspaces = "projects"
    }
}

struct AgentStatusChangedPayload: Codable, Equatable, Sendable {
    let agent_id: String
    let online: Bool
    /// Absent: the cached value stays.
    var agent_protocol_version: Int? = nil
    /// Absent: the cached value stays.
    var strict_mode: Bool? = nil
}

struct FirstAgentPairedPayload: Codable, Equatable, Sendable {
    let agent_id: String
}

/// `session.attention` on the user-events channel: the wake notice every
/// paired computer sends; the relay stamps `agent_id` from the agent's tunnel.
/// It passes the relay, so only these fields are read: a title, workspace,
/// kind or exit reason that an agent in compatible mode adds for older apps
/// is never decoded.
struct SessionAttentionUserEvent: Codable, Equatable, Sendable {
    let session_id: String
    let reason: String
    let agent_id: String
    var request_id: String? = nil
    var request_tool_kind: String? = nil

    /// The request its Allow and Deny answer: only a permission names one.
    var alertRequestId: String? {
        guard reason == "awaiting_permission" else { return nil }
        return request_id.flatMap { $0.isBlank ? nil : $0 }
    }

    /// The alert this attention posts, as a delivered alert reads back.
    var alert: DeliveredAlert {
        DeliveredAlert(
            sessionId: session_id,
            agentId: agent_id,
            reason: reason,
            exitReason: nil,
            requestId: alertRequestId
        )
    }

    private enum CodingKeys: String, CodingKey {
        case session_id
        case reason
        case agent_id
        case request_id
        case request_tool_kind
    }
}

/// `session.attention_cleared` on the user-events channel: the attention a
/// `session.attention` announced is over (answered, or the session is gone).
struct SessionAttentionClearedUserEvent: Codable, Equatable, Sendable {
    let session_id: String
    let agent_id: String
}

/// An attention change of any computer, from the user-events channel. One
/// stream for both kinds keeps their order: a clear must not overtake the
/// alert it removes, nor the next alert of the same session.
enum AttentionUserEvent: Equatable, Sendable {
    case raised(SessionAttentionUserEvent)
    case cleared(agentId: String, sessionId: String)
}

/// Demux for the agent-scoped `ws/events` channel (Android
/// `AgentEventBus.parseAndEmit`). Pure so tests can drive the full fixture
/// matrix without WebSocket plumbing.
///
/// Drop rules (Android parity): a malformed outer envelope, a payload that
/// is not the expected shape, and a payload that fails type-specific
/// decoding all return nil (message dropped). Only a well-formed envelope
/// with an unrecognized `type` becomes `.unknownEnvelopeType`.
enum AgentEnvelopeDemux {
    static func demux(_ text: String) -> AgentEvent? {
        guard let envelope = EventEnvelope(text: text) else { return nil }
        switch envelope.type {
        case "sessions.changed":
            return decode(SessionsChangedPayload.self, from: envelope).map { .sessionsChanged($0.sessions) }
        case "session.updated":
            return decode(SessionUpdatedPayload.self, from: envelope).map { .sessionUpdated($0.session) }
        case "session.attention":
            return decode(SessionUpdatedPayload.self, from: envelope).map { .sessionAttention($0.session) }
        case "projects.changed":
            return decode(WorkspacesChangedPayload.self, from: envelope).map { .workspacesChanged($0.workspaces) }
        case "git.changed":
            guard let payload = envelope.payloadObject else { return nil }
            return .gitChanged(
                workspaceName: payload["project_name"] as? String ?? "",
                toplevel: payload["toplevel"] as? String,
                commonDir: payload["common_dir"] as? String
            )
        case "git.job.progress":
            return decode(GitJobResponse.self, from: envelope).map { .gitJobProgress($0) }
        case "git.job.done":
            return decode(GitJobResponse.self, from: envelope).map { .gitJobDone($0) }
        case "voice.changed":
            return decode(VoiceStatusResponse.self, from: envelope).map { .voiceChanged($0) }
        case "agent_settings.changed":
            return decode(AgentSettingsResponse.self, from: envelope).map { .agentSettingsChanged($0) }
        case "previews.changed":
            return decode(PreviewsChangedPayload.self, from: envelope).map { .previewsChanged($0) }
        case "autoscan.status":
            return decode(AutoScanInstanceDto.self, from: envelope).map { .autoScanStatus($0) }
        case "autoscan.list.changed":
            return decode(AutoScanListResponse.self, from: envelope).map { .autoScanListChanged($0) }
        case "autoscan.event":
            return demuxAutoScanEvent(envelope)
        case "secure_devices.changed":
            return .secureDevicesChanged
        case "custom_agent_types.changed":
            return decode(CustomAgentTypesResponse.self, from: envelope).map { .customAgentTypesChanged($0) }
        default:
            return .unknownEnvelopeType(type: envelope.type, raw: text)
        }
    }

    /// `{project_name, event: {seq, ts, type, payload}}` — `event` not being
    /// an object drops the message; every inner field falls back to a
    /// default. `seq` is 64-bit (can exceed 2^53).
    private static func demuxAutoScanEvent(_ envelope: EventEnvelope) -> AgentEvent? {
        guard let payload = envelope.payloadObject else { return nil }
        let workspaceName = payload["project_name"] as? String ?? ""
        guard let event = payload["event"] as? [String: Any] else { return nil }
        let seq = (event["seq"] as? NSNumber)?.int64Value ?? 0
        let ts = event["ts"] as? String ?? ""
        let type = event["type"] as? String ?? ""
        let innerPayload = event["payload"] as? [String: Any] ?? [:]
        return .autoScanEvent(
            workspaceName: workspaceName,
            seq: seq,
            ts: ts,
            payload: ScanPayloadParser.parse(type: type, payload: innerPayload)
        )
    }

    private static func decode<T: Decodable>(_ type: T.Type, from envelope: EventEnvelope) -> T? {
        guard let data = envelope.payloadData else { return nil }
        return try? WireJSON.decoder().decode(T.self, from: data)
    }
}

/// Outer `{type, payload}` envelope shared by both event channels. Both
/// fields are required; a missing/invalid one drops the whole message.
struct EventEnvelope {
    let type: String
    let payloadObject: [String: Any]?

    init?(text: String) {
        guard
            let object = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any],
            let type = object["type"] as? String,
            object["payload"] != nil
        else { return nil }
        self.type = type
        self.payloadObject = object["payload"] as? [String: Any]
    }

    /// Payload re-serialized for `Decodable` payload models; nil when the
    /// payload is not a JSON object.
    var payloadData: Data? {
        guard let payloadObject else { return nil }
        return try? JSONSerialization.data(withJSONObject: payloadObject)
    }
}
