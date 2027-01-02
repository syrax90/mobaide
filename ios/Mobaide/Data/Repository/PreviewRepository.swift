import Foundation
import Observation

/// `state` holds the grants, `enabled` and `reason`: `previews.changed` keeps it
/// fresh, and leaving the connected state clears it. The grant calls are agent
/// calls, on the request channel; the launch call is the relay's own.
@MainActor
@Observable
final class PreviewRepository {
    /// What the connected agent's version says about previews.
    struct AgentSupport: Equatable {
        var offered = false
        /// The user can allow previews in strict mode; without it they stay off there.
        var strictOptIn = false
    }

    private(set) var state: PreviewsChangedPayload?

    @ObservationIgnored private let agentAPI: AgentAPI
    @ObservationIgnored private let relayAPI: PreviewRelayAPI
    @ObservationIgnored private let agentEventBus: AgentEventBus
    @ObservationIgnored private let sessionManager: SessionManager
    @ObservationIgnored private var subscriptions: [Task<Void, Never>] = []
    /// Bumped by every `previews.changed`, so an older answer never overwrites one.
    @ObservationIgnored private var events = 0
    /// The relay's answer, per relay URL: it moves only with a relay deploy.
    @ObservationIgnored private var relaySupport: [String: Bool] = [:]
    /// Agents with full `AgentSupport`. Only that is kept: an agent update can add what is missing.
    @ObservationIgnored private var fullSupport: Set<String> = []

    init(
        agentAPI: AgentAPI,
        relayAPI: PreviewRelayAPI,
        agentEventBus: AgentEventBus,
        sessionManager: SessionManager
    ) {
        self.agentAPI = agentAPI
        self.relayAPI = relayAPI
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
                if case .previewsChanged(let payload) = event {
                    self?.events += 1
                    self?.state = payload
                }
            }
        })
        let states = sessionManager.authStates()
        subscriptions.append(Task { [weak self] in
            for await state in states where state != .fullyConnected {
                self?.state = nil
            }
        })
    }

    /// `capabilities.preview` of the relay: the session menus offer Preview only then.
    func relaySupported() async throws -> Bool {
        guard let relay = await agentAPI.agent()?.relayServerURL else { return false }
        if let known = relaySupport[relay] { return known }
        let supported = try await relayAPI.getVersion().previewCapability
        relaySupport[relay] = supported
        return supported
    }

    func agentSupport() async throws -> AgentSupport {
        guard let agentId = await agentAPI.agent()?.agentId else { return AgentSupport() }
        let full = AgentSupport(offered: true, strictOptIn: true)
        if fullSupport.contains(agentId) { return full }
        let version = try await agentAPI.getAgentVersion()
        let support = AgentSupport(offered: version.previewCapability, strictOptIn: version.previewsStrictCapability)
        if support == full { fullSupport.insert(agentId) }
        return support
    }

    /// The grants of the agent and the port hints of `sessionId`. A snapshot that arrived meanwhile wins.
    @discardableResult
    func list(sessionId: String?) async throws -> PreviewsResponse {
        let before = events
        let answer = try await agentAPI.getPreviews(sessionId: sessionId)
        if events == before {
            state = PreviewsChangedPayload(enabled: answer.enabled, reason: answer.reason, grants: answer.grants)
        }
        return answer
    }

    /// Makes (or reuses) the grant for `port` and asks the relay for a launch
    /// link, which opens the preview at `path` (`/` when nil). The link works
    /// once, for 60 s: never store or log it.
    func launchURL(port: Int, sessionId: String?, path: String?) async throws -> URL {
        let grant = try await agentAPI.createPreview(port: port, sessionId: sessionId)
        let launch = try await relayAPI.launch(grantId: grant.id, path: path)
        guard let url = URL(string: launch.url), let scheme = url.scheme?.lowercased(),
              scheme == "https" || scheme == "http" else {
            throw APIError(code: -1, errorBody: "Unusable preview link")
        }
        return url
    }

    /// The agent sends `previews.changed` when the grant closes.
    func stop(grantId: String) async throws {
        try await agentAPI.deletePreview(grantId: grantId)
    }
}
