import Foundation
import Observation

/// State for the terminal's sessions drawer: a tree of the account's agents,
/// each online one with its sessions by workspace. The connected agent's lists
/// are the bus-fed caches; other agents' come from their own channels, held
/// through `OtherAgentChannels` while the drawer is open.
@MainActor
@Observable
final class SessionsPanelModel {
    /// One agent of the tree.
    struct AgentNode: Equatable {
        let agentId: String
        let name: String
        let online: Bool
        /// The agent of the session on screen.
        let connected: Bool

        /// Another agent that is offline is a header only: no channel, no
        /// sessions, no "+". The agent on screen keeps its node while offline,
        /// since its list is what the screen was opened from.
        var expandable: Bool { connected || online }
    }

    struct GroupHeader: Equatable {
        let agentId: String
        /// `SessionGroup.key`.
        let key: String
        let workspace: String?
        /// The rows that stay; a departing row is not counted.
        let count: Int
        let expanded: Bool
        /// A session can start in this workspace now.
        let canCreate: Bool

        var label: String { workspace ?? "Other folders" }
    }

    /// One line of the tree, flattened so one list shows it.
    enum Row: Equatable, Identifiable {
        case agent(AgentNode, expanded: Bool)
        case note(agentId: String, text: String)
        case group(GroupHeader)
        case session(agentId: String, session: SessionResponse, connected: Bool)

        var id: String {
            switch self {
            case .agent(let node, _): "agent:\(node.agentId)"
            case .note(let agentId, _): "note:\(agentId)"
            case .group(let header): "group:\(header.agentId)/\(header.key)"
            case .session(let agentId, let session, _): Self.sessionRowId(agentId: agentId, sessionId: session.session_id)
            }
        }

        static func sessionRowId(agentId: String, sessionId: String) -> String {
            "session:\(agentId)/\(sessionId)"
        }
    }

    struct StopTarget: Equatable {
        let agentId: String
        let sessionId: String
    }

    /// An agent of the tree and whether its snapshot has arrived.
    struct AgentListing: Equatable {
        let agentId: String
        let synced: Bool
    }

    private(set) var sessions: [SessionResponse] = []
    /// False until the connected agent has pushed its snapshot over a live
    /// bus; its node shows "Reconnecting…" instead of an empty list meanwhile.
    private(set) var synced = false
    private(set) var workspaces: [WorkspaceInfo] = []
    private(set) var customTypeNames: [String: String] = [:]
    private(set) var agents: [AgentSummaryResponse] = []
    /// The session a panel-started stop is waiting on, if any; every stop
    /// control of the panel is disabled while it is set.
    private(set) var stopping: StopTarget?
    let connectedAgentId: String?

    private let sessionRepository: SessionRepository
    private let agentEventBus: AgentEventBus
    private let workspacesRepository: WorkspacesRepository
    private let customAgentTypesRepository: CustomAgentTypesRepository
    private let agentRepository: AgentRepository
    private let otherAgentChannels: OtherAgentChannels
    private let folds: SessionsPanelFolds
    @ObservationIgnored private var listSynced = false
    @ObservationIgnored private var busConnected = false
    @ObservationIgnored private var isOpen = false
    @ObservationIgnored private var isAppActive = true
    @ObservationIgnored private var holds: [String: OtherAgentHold] = [:]
    @ObservationIgnored private var revealSessionId: String?
    @ObservationIgnored private var revealedKey: String?

    init(
        sessionRepository: SessionRepository,
        agentEventBus: AgentEventBus,
        workspacesRepository: WorkspacesRepository,
        customAgentTypesRepository: CustomAgentTypesRepository,
        agentRepository: AgentRepository,
        otherAgentChannels: OtherAgentChannels,
        folds: SessionsPanelFolds,
        connectedAgentId: String?
    ) {
        self.sessionRepository = sessionRepository
        self.agentEventBus = agentEventBus
        self.workspacesRepository = workspacesRepository
        self.customAgentTypesRepository = customAgentTypesRepository
        self.agentRepository = agentRepository
        self.otherAgentChannels = otherAgentChannels
        self.folds = folds
        self.connectedAgentId = connectedAgentId
        // Seeded from the caches rather than empty: a terminal that opens with
        // the drawer already up (a stop hand-off) must not flash
        // "Reconnecting…" on its first frame.
        sessions = sessionRepository.currentSessions
        listSynced = sessionRepository.sessionsSynced
        busConnected = agentEventBus.currentConnectionState == .connected
        synced = listSynced && busConnected
        workspaces = workspacesRepository.currentWorkspaces
        customTypeNames = Self.typeNames(customAgentTypesRepository.currentTypes)
        agents = agentRepository.currentAgents
    }

    convenience init(container: AppContainer) {
        self.init(
            sessionRepository: container.sessionRepository,
            agentEventBus: container.agentEventBus,
            workspacesRepository: container.workspacesRepository,
            customAgentTypesRepository: container.customAgentTypesRepository,
            agentRepository: container.agentRepository,
            otherAgentChannels: container.otherAgentChannels,
            folds: container.sessionsPanelFolds,
            connectedAgentId: container.tokenStore.getAgentId()
        )
    }

    // MARK: - Tree

    /// The account's agents in the account's order, so the tree does not
    /// reshuffle as the user moves between them. The agent on screen is listed
    /// even before the account's list has it.
    var tree: [AgentNode] {
        var nodes = agents.map {
            AgentNode(agentId: $0.agent_id, name: $0.name, online: $0.online, connected: $0.agent_id == connectedAgentId)
        }
        if let connectedAgentId, !nodes.contains(where: \.connected) {
            nodes.insert(
                AgentNode(agentId: connectedAgentId, name: "Connected agent", online: true, connected: true),
                at: 0
            )
        }
        return nodes
    }

    /// An agent whose list arrives after the drawer opens pushes every row
    /// below it down the tree.
    var agentListings: [AgentListing] {
        tree.map { node in
            AgentListing(
                agentId: node.agentId,
                synced: node.connected ? synced : otherAgentChannels.states[node.agentId]?.synced == true
            )
        }
    }

    /// `departingSessionId` is the connected agent's stopped session whose row
    /// may still be listed: its group does not count it.
    func rows(departingSessionId: String?) -> [Row] {
        var rows: [Row] = []
        for node in tree {
            let expanded = node.expandable && !folds.isCollapsed(node.agentId)
            rows.append(.agent(node, expanded: expanded))
            if expanded {
                rows += body(of: node, departingSessionId: node.connected ? departingSessionId : nil)
            }
        }
        return rows
    }

    private func body(of node: AgentNode, departingSessionId: String?) -> [Row] {
        let listed: [SessionResponse]
        let listedWorkspaces: [WorkspaceInfo]
        if node.connected {
            guard synced else {
                let text = otherAgentChannels.blockMessage(for: node.agentId) ?? "Reconnecting…"
                return [.note(agentId: node.agentId, text: text)]
            }
            listed = sessions
            listedWorkspaces = workspaces
        } else {
            guard let state = otherAgentChannels.states[node.agentId], state.synced else {
                let text = otherAgentChannels.blockMessage(for: node.agentId) ?? "Connecting…"
                return [.note(agentId: node.agentId, text: text)]
            }
            listed = state.sessions
            listedWorkspaces = state.workspaces
        }
        let groups = SessionsTree.group(listed, workspaces: listedWorkspaces)
        guard !groups.isEmpty else { return [.note(agentId: node.agentId, text: "No active sessions")] }
        var rows: [Row] = []
        for group in groups {
            let count = group.sessions.filter { $0.session_id != departingSessionId }.count
            // A group that only a departing row still names has nothing left
            // to show or start.
            if !group.configured && count == 0 { continue }
            let foldKey = SessionsPanelFolds.groupKey(agentId: node.agentId, groupKey: group.key)
            // A workspace whose last row is departing reads as empty at once,
            // while the row stays for its fade.
            let expanded = count == 0 || !folds.isCollapsed(foldKey)
            rows.append(.group(GroupHeader(
                agentId: node.agentId,
                key: group.key,
                workspace: group.workspace,
                count: count,
                expanded: expanded,
                canCreate: node.online && group.configured && group.workspace != nil
            )))
            if expanded {
                rows += group.sessions.map { .session(agentId: node.agentId, session: $0, connected: node.connected) }
            }
        }
        return rows
    }

    /// The agent's session list as the panel knows it; the stop dialog reads
    /// whether another session shares the worktree from it.
    func sessions(ofAgent agentId: String?) -> [SessionResponse] {
        guard let agentId, agentId != connectedAgentId else { return sessions }
        return otherAgentChannels.states[agentId]?.sessions ?? []
    }

    /// An agent id, or `<agentId>/<group key>` for a workspace group.
    func toggleFold(_ key: String) {
        folds.toggle(key)
    }

    /// The session on screen is never left inside a folded node: its agent
    /// and workspace unfold when this panel first knows its group and each
    /// time the drawer opens, as an editor reveals the active file. A fold made
    /// while the drawer is open stays.
    func reveal(sessionId: String) {
        revealSessionId = sessionId
        revealIfKnown()
    }

    private func revealIfKnown() {
        guard let agentId = connectedAgentId, let sessionId = revealSessionId,
              let group = SessionsTree.group(sessions, workspaces: workspaces)
                .first(where: { $0.sessions.contains { $0.session_id == sessionId } })
        else { return }
        let key = SessionsPanelFolds.groupKey(agentId: agentId, groupKey: group.key)
        guard key != revealedKey else { return }
        revealedKey = key
        folds.expand([agentId, key])
    }

    // MARK: - Other agents' channels

    /// Each other online agent's channel is held only while the drawer shows,
    /// and let go when it closes (the channel lingers for a quick reopen).
    func setOpen(_ open: Bool) {
        if open && !isOpen {
            revealedKey = nil
            revealIfKnown()
        }
        isOpen = open
        syncHolds()
    }

    /// The holds also end while the app is in the background, so the linger
    /// closes the sockets there (Android holds them only while the screen is
    /// started). Kept apart from `setOpen`: a resume is not a drawer opening.
    func setAppActive(_ active: Bool) {
        isAppActive = active
        syncHolds()
    }

    /// `online` comes from the agent list, never from a socket: an offline
    /// computer's socket is accepted and then closed with 4012, so it would
    /// read as connected for a moment.
    private func syncHolds() {
        let wanted = isOpen && isAppActive
            ? Set(agents.filter { $0.online && $0.agent_id != connectedAgentId }.map(\.agent_id))
            : []
        for (agentId, hold) in holds where !wanted.contains(agentId) {
            hold.release()
            holds[agentId] = nil
        }
        for agentId in wanted where holds[agentId] == nil {
            holds[agentId] = otherAgentChannels.acquire(agentId)
        }
    }

    // MARK: - Observation

    func observeSessions() async {
        for await list in sessionRepository.sessions() {
            sessions = list
            revealIfKnown()
        }
    }

    // A snapshot from a dropped tunnel is not agent-authoritative (see
    // `SessionRepository`), so the list reads as synced only while the bus is up.
    func observeSessionsSynced() async {
        for await flag in sessionRepository.sessionsSyncedStates() {
            listSynced = flag
            synced = listSynced && busConnected
        }
    }

    func observeConnection() async {
        for await state in agentEventBus.connectionStates() {
            busConnected = state == .connected
            synced = listSynced && busConnected
        }
    }

    func observeWorkspaces() async {
        for await list in workspacesRepository.workspaces() {
            workspaces = list
            revealIfKnown()
        }
    }

    func observeCustomTypes() async {
        for await types in customAgentTypesRepository.types() {
            customTypeNames = Self.typeNames(types)
        }
    }

    func observeAgents() async {
        for await list in agentRepository.agents() {
            agents = list
            syncHolds()
        }
    }

    // MARK: - Stop

    struct StoppedSession: Equatable {
        /// The open session to show instead when the stopped one is on screen,
        /// or nil when none is left.
        let nextSessionId: String?
    }

    /// The row disappears through its agent's `sessions.changed` push, so no
    /// refetch. One stop at a time across the panel: a second call returns
    /// nil. A 404 counts as stopped. `agentId` nil is the connected agent.
    func stopSession(
        _ id: String,
        agentId: String? = nil,
        force: Bool,
        removeWorktree: Bool = false
    ) async throws -> StoppedSession? {
        guard stopping == nil else { return nil }
        guard let agentId, agentId != connectedAgentId else {
            stopping = StopTarget(agentId: connectedAgentId ?? "", sessionId: id)
            defer { stopping = nil }
            // Positions are read before the request: the agent's push can drop
            // the stopped row before the stop resolves.
            let snapshot = SessionsTree.displayOrder(SessionsTree.group(
                sessionRepository.currentSessions,
                workspaces: workspacesRepository.currentWorkspaces
            ))
            do {
                try await sessionRepository.deleteSession(id: id, force: force, removeWorktree: removeWorktree)
            } catch let error as APIError where error.code == 404 {}
            return StoppedSession(nextSessionId: Self.nearestOpenSessionId(
                snapshot: snapshot,
                current: sessionRepository.currentSessions,
                stoppedId: id
            ))
        }
        stopping = StopTarget(agentId: agentId, sessionId: id)
        defer { stopping = nil }
        try await otherAgentChannels.stopSession(
            agentId: agentId,
            sessionId: id,
            force: force,
            removeWorktree: removeWorktree
        )
        // Another agent's session is never the one on screen.
        return StoppedSession(nextSessionId: nil)
    }

    /// The closest open session to the stopped row — below first, then above,
    /// widening outward. Positions come from `snapshot`, the rows in the
    /// panel's tree order when the stop was confirmed; a candidate must still
    /// be open in `current`.
    static func nearestOpenSessionId(
        snapshot: [SessionResponse],
        current: [SessionResponse],
        stoppedId: String
    ) -> String? {
        guard let index = snapshot.firstIndex(where: { $0.session_id == stoppedId }) else { return nil }
        let open = Set(current.filter { SessionDisplay.canStop($0.state) }.map(\.session_id))
        for distance in 1..<snapshot.count {
            for candidate in [index + distance, index - distance] where snapshot.indices.contains(candidate) {
                let id = snapshot[candidate].session_id
                if open.contains(id) { return id }
            }
        }
        return nil
    }

    /// Best effort: the cached list from the agents screen still renders.
    func refreshAgents() async {
        try? await agentRepository.refreshAgents()
    }

    private static func typeNames(_ types: [CustomAgentTypeDto]) -> [String: String] {
        Dictionary(types.map { ("custom_\($0.id)", $0.name) }, uniquingKeysWith: { _, last in last })
    }
}
