import Foundation
import Observation

/// The connected agent's own settings. Reconciled by `agent_settings.changed`,
/// a full snapshot the agent also republishes on every events-channel
/// connect, so an agent switch needs no REST refresh; leaving the connected
/// state clears it.
@MainActor
@Observable
final class AgentSettingsRepository {
    private(set) var settings: AgentSettingsResponse?
    /// The last probe found `capabilities.agent_settings.antigravity_key` and
    /// an available `antigravity` CLI. Cleared with `settings`.
    private(set) var antigravityKeyOffered = false
    /// The last probe found `capabilities.agent_settings.previews`. Cleared with `settings`.
    private(set) var previewsSettingOffered = false
    /// The agent has the "Allow previews" switch and has sent its value.
    var offersPreviewsSetting: Bool { previewsSettingOffered && settings?.previews != nil }
    /// The last probe found `capabilities.agent_settings.previews_strict`: the
    /// switch also works in strict mode. Cleared with `settings`.
    private(set) var previewsStrictOffered = false
    /// The last probe found `capabilities.agent_settings.continue_interrupted_chats`.
    /// Cleared with `settings`.
    private(set) var continueChatsOffered = false

    @ObservationIgnored private let agentAPI: AgentAPI
    @ObservationIgnored private let agentEventBus: AgentEventBus
    @ObservationIgnored private let sessionManager: SessionManager
    @ObservationIgnored private var subscriptions: [Task<Void, Never>] = []
    /// Bumped by every `agent_settings.changed`, so an older answer never overwrites one.
    @ObservationIgnored private var events = 0

    init(agentAPI: AgentAPI, agentEventBus: AgentEventBus, sessionManager: SessionManager) {
        self.agentAPI = agentAPI
        self.agentEventBus = agentEventBus
        self.sessionManager = sessionManager
    }

    /// Idempotent. Subscribe before `AgentEventBus.start()` so the snapshot the
    /// bus re-pushes on connect is not missed (the events stream has no replay).
    func start() {
        guard subscriptions.isEmpty else { return }
        let events = agentEventBus.events()
        subscriptions.append(Task { [weak self] in
            for await event in events {
                if case .agentSettingsChanged(let settings) = event {
                    self?.events += 1
                    self?.settings = settings
                }
            }
        })
        let states = sessionManager.authStates()
        subscriptions.append(Task { [weak self] in
            for await state in states where state != .fullyConnected {
                self?.settings = nil
                self?.antigravityKeyOffered = false
                self?.previewsSettingOffered = false
                self?.previewsStrictOffered = false
                self?.continueChatsOffered = false
            }
        })
    }

    struct Capabilities: Equatable {
        /// `capabilities.agent_settings.keep_awake`.
        let keepAwake: Bool
        /// `capabilities.agent_settings.antigravity_key` and the agent lists
        /// the `antigravity` CLI as available.
        let antigravityKey: Bool
        /// `capabilities.agent_settings.previews`: the "Allow previews" switch.
        var previews = false
    }

    /// The agent-settings capabilities of the connected agent, from one
    /// `GET /api/version`.
    func probeCapabilities() async throws -> Capabilities {
        let version = try await agentAPI.getAgentVersion()
        let found = Capabilities(
            keepAwake: version.keepAwakeCapability,
            antigravityKey: version.antigravityKeyCapability,
            previews: version.previewsSettingCapability
        )
        antigravityKeyOffered = found.antigravityKey
        previewsSettingOffered = found.previews
        previewsStrictOffered = version.previewsStrictCapability
        continueChatsOffered = version.continueInterruptedChatsCapability
        return found
    }

    /// A snapshot that arrived while this request was in flight is newer and wins.
    @discardableResult
    func refresh() async throws -> AgentSettingsResponse {
        let before = events
        let answer = try await agentAPI.getAgentSettings()
        if events == before { settings = answer }
        return answer
    }

    /// Applied on the agent before it answers, for every client of it.
    @discardableResult
    func setKeepAwake(_ enabled: Bool) async throws -> AgentSettingsResponse {
        let before = events
        let answer = try await agentAPI.setKeepAwake(enabled: enabled)
        if events == before { settings = answer }
        return answer
    }

    /// Whether a chat whose turn a restart of the agent cut continues by itself.
    @discardableResult
    func setContinueInterruptedChats(_ enabled: Bool) async throws -> AgentSettingsResponse {
        let before = events
        let answer = try await agentAPI.setContinueInterruptedChats(enabled: enabled)
        if events == before { settings = answer }
        return answer
    }

    /// Turning previews off closes every preview of the agent. In strict mode
    /// the agent allows them only with `acceptUnencrypted`, after the user said so.
    @discardableResult
    func setPreviewsAllowed(_ allowed: Bool, acceptUnencrypted: Bool = false) async throws -> AgentSettingsResponse {
        let before = events
        let answer = try await agentAPI.setPreviewsAllowed(allowed, acceptUnencrypted: acceptUnencrypted)
        if events == before { settings = answer }
        return answer
    }

    /// The key goes straight to the agent and is not kept here.
    @discardableResult
    func saveAntigravityKey(_ apiKey: String) async throws -> AntigravityKeySaveResponse {
        let before = events
        let answer = try await agentAPI.saveAntigravityKey(apiKey)
        if events == before { settings = answer.settings }
        return answer
    }

    @discardableResult
    func removeAntigravityKey() async throws -> AgentSettingsResponse {
        let before = events
        let answer = try await agentAPI.removeAntigravityKey()
        if events == before { settings = answer }
        return answer
    }

    /// `useFor` replaces the whole set on the agent.
    @discardableResult
    func setAntigravityUseFor(_ useFor: [String]) async throws -> AgentSettingsResponse {
        let before = events
        let answer = try await agentAPI.setAntigravityUseFor(useFor)
        if events == before { settings = answer }
        return answer
    }
}
