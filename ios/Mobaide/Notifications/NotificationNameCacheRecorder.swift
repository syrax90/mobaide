import Foundation

/// Feeds the notification name cache from what the app already reads: the
/// session rows of the connected agent (all of which reach
/// `SessionRepository`) and the agent list. The auth state selects the account.
@MainActor
final class NotificationNameCacheRecorder {
    private let writer: NotificationNameCacheWriter
    private let authStates: @Sendable () -> AsyncStream<AuthState>
    private let sessions: @MainActor () -> AsyncStream<[SessionResponse]>
    private let agents: @MainActor () -> AsyncStream<[AgentSummaryResponse]>
    private let signedInUserId: @Sendable () -> String?
    private let connectedAgentId: @Sendable () -> String?
    private var tasks: [Task<Void, Never>] = []

    init(
        writer: NotificationNameCacheWriter,
        authStates: @escaping @Sendable () -> AsyncStream<AuthState>,
        sessions: @escaping @MainActor () -> AsyncStream<[SessionResponse]>,
        agents: @escaping @MainActor () -> AsyncStream<[AgentSummaryResponse]>,
        signedInUserId: @escaping @Sendable () -> String?,
        connectedAgentId: @escaping @Sendable () -> String?
    ) {
        self.writer = writer
        self.authStates = authStates
        self.sessions = sessions
        self.agents = agents
        self.signedInUserId = signedInUserId
        self.connectedAgentId = connectedAgentId
    }

    /// Idempotent. Before `AgentEventBus.start()`, like the other subscribers.
    func start() {
        guard tasks.isEmpty else { return }
        let states = authStates()
        tasks.append(Task { [writer, signedInUserId] in
            for await state in states {
                switch state {
                case .userOnly, .fullyConnected:
                    if let userId = signedInUserId(), WireID.isValidUserId(userId) {
                        await writer.activate(userId: userId)
                    }
                case .unauthenticated:
                    await writer.deactivate()
                case .incompatibleServer:
                    break
                }
            }
        })
        let lists = sessions()
        tasks.append(Task { [writer, connectedAgentId] in
            for await list in lists where !list.isEmpty {
                guard let agentId = connectedAgentId(), WireID.isValidAgentId(agentId) else { continue }
                await writer.record(Self.entries(list, agentId: agentId))
            }
        })
        // An empty list is the cache of a signed-out or starting app, never a
        // refresh that matters: an account with no computer gets no push.
        let agentLists = agents()
        tasks.append(Task { [writer] in
            for await list in agentLists where !list.isEmpty {
                await writer.replaceAgents(Dictionary(
                    list.map { ($0.agent_id, $0.name) }, uniquingKeysWith: { first, _ in first }
                ))
            }
        })
    }

    private nonisolated static func entries(
        _ list: [SessionResponse], agentId: String
    ) -> [String: NotificationNameCache.Session] {
        var entries: [String: NotificationNameCache.Session] = [:]
        for session in list where WireID.isValidSessionId(session.session_id) {
            entries[session.session_id] = NotificationNameCache.Session(
                agent_id: agentId,
                title: session.title,
                workspace_name: session.workspace_name,
                kind_label: AttentionContent.kindFallbackLabel(session),
                updated_at: 0
            )
        }
        return entries
    }
}
