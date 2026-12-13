import Foundation

/// App-scoped live workspace list (Android `WorkspacesRepository`). Push-driven off
/// the agent event bus: every `projects.changed` carries the full authoritative
/// snapshot, so mutations never patch local state — they call REST and the bus
/// echo reconciles the cache. REST seeds the cache only while it is still empty.
/// Leaving `.fullyConnected` empties it, as in `SessionRepository`.
@MainActor
final class WorkspacesRepository {
    private let agentAPI: AgentAPI
    private let agentEventBus: AgentEventBus
    private let sessionManager: SessionManager
    private let broadcaster = Broadcaster<[WorkspaceInfo]>.stateFlow()

    private(set) var currentWorkspaces: [WorkspaceInfo] = []
    private var subscription: Task<Void, Never>?
    private var authSubscription: Task<Void, Never>?
    /// Bumped when the caches are emptied, so a REST answer of the computer
    /// before never lands in the caches of the next one.
    private var computerEpoch = 0
    /// Counts the pushed snapshots, so a reorder answer never lands over a newer one.
    private var snapshots = 0

    // In-session Linear metadata cache keyed by workspace name, feeding the form's
    // auto-scan filter subform so reopening a workspace does not refetch.
    private var labelCache: [String: [LinearLabelDto]] = [:]
    private var stateCache: [String: [LinearStateDto]] = [:]

    init(agentAPI: AgentAPI, agentEventBus: AgentEventBus, sessionManager: SessionManager) {
        self.agentAPI = agentAPI
        self.agentEventBus = agentEventBus
        self.sessionManager = sessionManager
        broadcaster.emit([])
    }

    func workspaces() -> AsyncStream<[WorkspaceInfo]> {
        broadcaster.subscribe()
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
        let authStates = sessionManager.authStates()
        authSubscription = Task { [weak self] in
            for await state in authStates where state != .fullyConnected {
                self?.forgetComputer()
            }
        }
    }

    /// The Linear metadata is keyed by workspace name, which another
    /// computer can use for another workspace.
    private func forgetComputer() {
        computerEpoch += 1
        labelCache = [:]
        stateCache = [:]
        setWorkspaces([])
    }

    private func apply(_ event: AgentEvent) {
        guard case .workspacesChanged(let list) = event else { return }
        snapshots += 1
        setWorkspaces(list)
    }

    private func setWorkspaces(_ list: [WorkspaceInfo]) {
        currentWorkspaces = list
        broadcaster.emit(list)
    }

    /// One-shot REST seed, used only when the bus has not populated the cache
    /// yet (Android guards `listWorkspaces()` on an empty snapshot). A failure is
    /// swallowed: the bus snapshot on connect is the authoritative source.
    @discardableResult
    func seedIfEmpty() async -> [WorkspaceInfo] {
        guard currentWorkspaces.isEmpty else { return currentWorkspaces }
        let epoch = computerEpoch
        guard let list = try? await agentAPI.getWorkspaces(), epoch == computerEpoch else {
            return currentWorkspaces
        }
        setWorkspaces(list)
        return list
    }

    // MARK: - Mutations (no local patch but the reorder's — the `projects.changed` echo reconciles)

    @discardableResult
    func createWorkspace(_ body: WorkspaceWrite) async throws -> WorkspaceInfo {
        try await mapConflict { try await agentAPI.createWorkspace(body) }
    }

    @discardableResult
    func updateWorkspace(currentName: String, body: WorkspaceUpdate) async throws -> WorkspaceInfo {
        try await mapConflict { try await agentAPI.updateWorkspace(currentName: currentName, update: body) }
    }

    func deleteWorkspace(name: String) async throws {
        try await mapConflict { try await agentAPI.deleteWorkspace(name: name) }
    }

    /// The one mutation that takes its answer into the cache: the answer is
    /// the agent's whole re-sorted list, and a tree that shows the new order
    /// must not wait for the `projects.changed` echo, which a down events
    /// socket would never deliver. A snapshot that lands while the request
    /// runs may be newer (a workspace added on another device), so it wins;
    /// the save's own echo follows it.
    @discardableResult
    func reorderWorkspaces(_ names: [String]) async throws -> [WorkspaceInfo] {
        let epoch = computerEpoch
        let before = snapshots
        let saved = try await mapConflict { try await agentAPI.reorderWorkspaces(WorkspaceOrderRequest(names: names)) }
        if epoch == computerEpoch, snapshots == before { setWorkspaces(saved) }
        return saved
    }

    // MARK: - Linear metadata (form auto-scan filter subform)

    func linearLabels(workspaceName: String, forceRefresh: Bool) async throws -> [LinearLabelDto] {
        if !forceRefresh, let cached = labelCache[workspaceName] { return cached }
        let epoch = computerEpoch
        let labels = try await agentAPI.getLinearLabels(workspaceName: workspaceName)
        if epoch == computerEpoch { labelCache[workspaceName] = labels }
        return labels
    }

    func linearStates(workspaceName: String, forceRefresh: Bool) async throws -> [LinearStateDto] {
        if !forceRefresh, let cached = stateCache[workspaceName] { return cached }
        let epoch = computerEpoch
        let states = try await agentAPI.getLinearStates(workspaceName: workspaceName)
        if epoch == computerEpoch { stateCache[workspaceName] = states }
        return states
    }

    private func mapConflict<T>(_ work: () async throws -> T) async throws -> T {
        do {
            return try await work()
        } catch let error as APIError where error.code == 409 {
            throw WorkspaceConflictError(detail: ConflictDetail.string(from: error.errorBody))
        }
    }
}
