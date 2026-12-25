import Foundation

/// The agent's own settings (PROTOCOL.md "keep the computer awake"), pinned by
/// `tests/protocol_fixtures/dto/agent/AgentSettingsResponse.json`. `state` is
/// an open vocabulary: a value this client does not know reads as "not active".
struct KeepAwakeStatus: Codable, Equatable, Sendable {
    static let stateOff = "off"
    static let stateActive = "active"
    static let stateFailed = "failed"
    static let stateUnsupported = "unsupported"

    let enabled: Bool
    let state: String
    let message: String?
}

/// The agent's Gemini API key for Antigravity. The key itself never reaches a client. `use_for` is an open vocabulary:
/// a value this client does not know is kept but never shown.
struct AntigravityKeyStatus: Codable, Equatable, Sendable {
    static let useForChat = "chat"
    static let useForTerminal = "terminal"
    static let useForAutoScan = "auto_scan"
    static let useForVoiceCleanup = "voice_cleanup"

    let key_saved: Bool
    let use_for: [String]
}

/// The "Continue interrupted chats after a restart" switch.
struct ContinueInterruptedChatsStatus: Codable, Equatable, Sendable {
    let enabled: Bool
}

/// `GET /api/agent/settings`, every settings write, and the
/// `agent_settings.changed` payload. `antigravity` is nil from an agent
/// without the key store, `previews` from one without dev-server previews,
/// `continue_interrupted_chats` from one that does not reopen chats.
struct AgentSettingsResponse: Codable, Equatable, Sendable {
    let keep_awake: KeepAwakeStatus
    let antigravity: AntigravityKeyStatus?
    let previews: PreviewsSettings?
    let continue_interrupted_chats: ContinueInterruptedChatsStatus?

    init(
        keep_awake: KeepAwakeStatus,
        antigravity: AntigravityKeyStatus? = nil,
        previews: PreviewsSettings? = nil,
        continue_interrupted_chats: ContinueInterruptedChatsStatus? = nil
    ) {
        self.keep_awake = keep_awake
        self.antigravity = antigravity
        self.previews = previews
        self.continue_interrupted_chats = continue_interrupted_chats
    }
}

/// `PUT /api/agent/settings/antigravity_key`. `note` is set when Google
/// could not be reached and the key was saved unchecked.
struct AntigravityKeySaveResponse: Codable, Equatable, Sendable {
    let keep_awake: KeepAwakeStatus
    let antigravity: AntigravityKeyStatus?
    let previews: PreviewsSettings?
    let continue_interrupted_chats: ContinueInterruptedChatsStatus?
    let note: String?

    var settings: AgentSettingsResponse {
        AgentSettingsResponse(
            keep_awake: keep_awake,
            antigravity: antigravity,
            previews: previews,
            continue_interrupted_chats: continue_interrupted_chats
        )
    }
}

/// `PUT /api/agent/settings/antigravity_key` body. A secret: never logged.
struct AntigravityKeySaveRequest: Encodable, Sendable {
    let api_key: String
}

/// `PUT /api/agent/settings/antigravity_use_for`: the full set of switches
/// that should be on; the others turn off.
struct AntigravityUseForRequest: Codable, Equatable, Sendable {
    let use_for: [String]
}

/// `PUT /api/agent/settings/keep_awake`; answers the full `AgentSettingsResponse`.
struct KeepAwakeSettingsRequest: Codable, Equatable, Sendable {
    let enabled: Bool
}

/// `PUT /api/agent/settings/continue_interrupted_chats`; answers the full `AgentSettingsResponse`.
struct ContinueInterruptedChatsRequest: Codable, Equatable, Sendable {
    let enabled: Bool
}
