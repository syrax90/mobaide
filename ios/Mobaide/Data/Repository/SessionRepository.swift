import Foundation

/// App-scoped live session list (Android `SessionRepository`). The list is
/// push-driven off the agent event bus — `sessions.changed` replaces the whole
/// snapshot, `session.updated`/`session.attention` upsert by id — so no screen
/// polls REST for it. Create/delete are thin pass-throughs to `AgentAPI`.
///
/// Leaving `.fullyConnected` empties the list, so a computer that never sends a
/// snapshot shows no sessions of the previous one.
@MainActor
final class SessionRepository {
    private let agentAPI: AgentAPI
    private let agentEventBus: AgentEventBus
    private let terminalSessionStore: TerminalSessionStore
    private let sessionManager: SessionManager
    private let broadcaster = Broadcaster<[SessionResponse]>.stateFlow()
    private let syncedBroadcaster = Broadcaster<Bool>.stateFlow()
    private let endedNoticeBroadcaster = Broadcaster<String>(replay: .latestClearable)

    private(set) var currentSessions: [SessionResponse] = []
    /// True while `currentSessions` holds a snapshot pushed by the currently
    /// connected agent. Absence from the list only means "this session is gone"
    /// while this is true — a list left over from a dropped tunnel can still
    /// show sessions the agent lost when it restarted.
    private(set) var sessionsSynced = false
    private var subscription: Task<Void, Never>?
    private var connectionSubscription: Task<Void, Never>?
    private var authSubscription: Task<Void, Never>?
    /// Bumped when the list is emptied, so a REST answer of the computer
    /// before never lands in the list of the next one.
    private var computerEpoch = 0

    init(
        agentAPI: AgentAPI,
        agentEventBus: AgentEventBus,
        terminalSessionStore: TerminalSessionStore,
        sessionManager: SessionManager
    ) {
        self.agentAPI = agentAPI
        self.agentEventBus = agentEventBus
        self.terminalSessionStore = terminalSessionStore
        self.sessionManager = sessionManager
        broadcaster.emit([])
        syncedBroadcaster.emit(false)
    }

    func sessions() -> AsyncStream<[SessionResponse]> {
        broadcaster.subscribe()
    }

    func sessionsSyncedStates() -> AsyncStream<Bool> {
        syncedBroadcaster.subscribe()
    }

    /// One-shot notices for a session that ended while the user was trying to
    /// open it, surfaced by whichever session list is on screen.
    func endedSessionNotices() -> AsyncStream<String> {
        endedNoticeBroadcaster.subscribe()
    }

    func notifySessionEnded(id: String) {
        endedNoticeBroadcaster.emit(id)
    }

    func clearEndedSessionNotice() {
        endedNoticeBroadcaster.clearReplay()
    }

    /// Idempotent. Subscribe before `AgentEventBus.start()` so the snapshot the
    /// bus re-pushes on connect is not missed (the events stream has no replay).
    func start() {
        guard subscription == nil else { return }
        let stream = agentEventBus.events()
        subscription = Task { [weak self] in
            for await event in stream {
                await self?.apply(event)
            }
        }
        // Only a full authoritative snapshot sets the flag; any non-connected
        // bus state clears it. The stream buffers every state while the
        // events task runs apart, so a `.connecting` read after the bus is
        // back up is stale: clearing then would undo the snapshot that
        // followed it (Android's conflated StateFlow never delivers it).
        let connectionStream = agentEventBus.connectionStates()
        connectionSubscription = Task { [weak self, agentEventBus] in
            for await state in connectionStream where state != .connected {
                guard agentEventBus.currentConnectionState != .connected else { continue }
                await self?.setSynced(false)
            }
        }
        // The auth state, not the bus state: a pull-to-refresh reconnects the
        // bus and must not flash an empty list.
        let authStates = sessionManager.authStates()
        authSubscription = Task { [weak self] in
            for await state in authStates where state != .fullyConnected {
                self?.forgetComputer()
            }
        }
    }

    private func forgetComputer() {
        computerEpoch += 1
        setSessions([])
        setSynced(false)
    }

    private func setSynced(_ value: Bool) {
        guard value != sessionsSynced else { return }
        sessionsSynced = value
        syncedBroadcaster.emit(value)
    }

    private func apply(_ event: AgentEvent) {
        switch event {
        case .sessionsChanged(let list):
            setSessions(list)
            setSynced(true)
        case .sessionUpdated(let session), .sessionAttention(let session):
            upsert(session)
        default:
            break
        }
    }

    /// Removal-driven eviction relies on `sessions.changed` always carrying the
    /// complete authoritative list (the agent re-pushes a full snapshot on every
    /// connect, and `upsert` only ever adds/replaces). A partial snapshot here
    /// would wrongly evict a still-live terminal.
    private func setSessions(_ list: [SessionResponse]) {
        let survivingIds = Set(list.map(\.session_id))
        let removedIds = currentSessions.map(\.session_id).filter { !survivingIds.contains($0) }
        currentSessions = list
        for id in removedIds {
            terminalSessionStore.evict(id)
        }
        // Every snapshot also re-seeds kind resolution: a terminal opened via
        // a cold-start deep link resolves its kind exactly once, and if that
        // one-shot fails the model would otherwise render the neutral key bar
        // for its whole life. Adoption is idempotent (first resolution wins).
        for session in list {
            terminalSessionStore.adoptKind(id: session.session_id, kind: session.kind)
        }
        broadcaster.emit(list)
    }

    private func upsert(_ session: SessionResponse) {
        var list = currentSessions
        if let index = list.firstIndex(where: { $0.session_id == session.session_id }) {
            list[index] = session
        } else {
            list.append(session)
        }
        setSessions(list)
    }

    func createSession(_ request: CreateSessionRequest) async throws -> SessionResponse {
        let epoch = computerEpoch
        let response = try await agentAPI.createSession(request)
        guard epoch == computerEpoch else { return response }
        // Publish the created session before the caller navigates into its
        // terminal: the terminal screen resolves the session kind (per-kind
        // control keys) from `currentSessions`, and the bus `sessions.changed`
        // snapshot arrives a network round-trip later. Reconciled idempotently
        // by that later snapshot.
        upsert(response)
        return response
    }

    /// A session the agent created for this client (a forked chat), published
    /// like a created session before the client opens it.
    func noteCreatedSession(_ session: SessionResponse) {
        upsert(session)
    }

    /// Opens the terminal session that installs the GitHub CLI or signs it in
    /// for Auto Scan, published like a created session.
    func createGitHubSetupSession(workspaceName: String, action: GitHubSetupAction) async throws -> SessionResponse {
        let epoch = computerEpoch
        let response = try await agentAPI.startGitHubSetup(
            GitHubSetupRequest(workspace_name: workspaceName, action: action)
        )
        guard epoch == computerEpoch else { return response }
        upsert(response)
        return response
    }

    func deleteSession(id: String, force: Bool, removeWorktree: Bool = false) async throws {
        try await agentAPI.deleteSession(sessionId: id, force: force, removeWorktree: removeWorktree)
        terminalSessionStore.evict(id)
    }

    @discardableResult
    func listSessions() async throws -> [SessionResponse] {
        let epoch = computerEpoch
        let list = try await agentAPI.listSessions()
        guard epoch == computerEpoch else { return currentSessions }
        setSessions(list)
        setSynced(true)
        return list
    }
}
