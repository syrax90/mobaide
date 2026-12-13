import Foundation
import Observation
import SwiftUI

/// Sessions list view state (Android `SessionListViewModel`). The list is
/// bus-driven via `SessionRepository`; connection state drives the reconnect
/// spinner. Auto-resume opens the last running session once on first load.
@MainActor
@Observable
final class SessionListModel {
    private(set) var sessions: [SessionResponse] = []
    private(set) var activeScans: [AutoScanInstanceDto] = []
    private(set) var isReconnecting = false
    private(set) var error: String?
    private(set) var notice: String?
    /// Live custom-type names keyed on the full wire kind (`custom_<id>`),
    /// the second link of the label chain (`kind_label` snapshot → this →
    /// "Custom").
    private(set) var customTypeNames: [String: String] = [:]
    private(set) var workspaces: [WorkspaceInfo] = []
    /// The user is dragging the workspaces into a new order.
    private(set) var isReordering = false
    let agentId: String?

    private let repository: SessionRepository
    private let agentEventBus: AgentEventBus
    private let preferencesStore: PreferencesStore
    private let autoScanRepository: AutoScanRepository
    private let customAgentTypesRepository: CustomAgentTypesRepository
    // `.latestClearable` so the one-shot auto-resume id survives the race where
    // `observeSessions` emits before the screen's `autoResumeEvents` task
    // subscribes, while `clearAutoResume()` (called by the screen after it
    // navigates) drops the cache so returning to the list does not replay it and
    // re-navigate. It fires at most once per model instance (didAttemptAutoResume).
    private let navBroadcaster = Broadcaster<String>(replay: .latestClearable)
    private var didAttemptAutoResume = false
    private let workspacesRepository: WorkspacesRepository?
    private let folds: SessionsPanelFolds?
    private let workspaceOrderSaves: WorkspaceOrderSaves

    init(
        repository: SessionRepository,
        agentEventBus: AgentEventBus,
        preferencesStore: PreferencesStore,
        autoScanRepository: AutoScanRepository,
        customAgentTypesRepository: CustomAgentTypesRepository,
        autoResumeClaim: AutoResumeClaim? = nil,
        agentId: String? = nil,
        workspacesRepository: WorkspacesRepository? = nil,
        folds: SessionsPanelFolds? = nil,
        workspaceOrderSaves: WorkspaceOrderSaves = WorkspaceOrderSaves()
    ) {
        self.repository = repository
        self.workspaceOrderSaves = workspaceOrderSaves
        self.agentId = agentId
        self.workspacesRepository = workspacesRepository
        self.folds = folds
        self.workspaces = workspacesRepository?.currentWorkspaces ?? []
        self.agentEventBus = agentEventBus
        self.preferencesStore = preferencesStore
        self.autoScanRepository = autoScanRepository
        self.customAgentTypesRepository = customAgentTypesRepository
        self.sessions = repository.currentSessions
        self.activeScans = autoScanRepository.currentScans
        self.customTypeNames = Self.typeNames(customAgentTypesRepository.currentTypes)
        // This list opened beneath a session or the wizard that an agent
        // switch put on top: the user is already in its sessions.
        if autoResumeClaim?.take(agentId: agentId) == true {
            didAttemptAutoResume = true
        }
    }

    var isEmpty: Bool { sessions.isEmpty && !isReconnecting }

    // MARK: - Tree

    /// The agent's sessions under its workspaces, in the agent's order or the
    /// order a save is writing.
    var groups: [SessionGroup] {
        let override = agentId.flatMap { workspaceOrderSaves.overrides[$0] }
        return SessionsTree.group(sessions, workspaces: SessionsTree.ordered(workspaces, by: override))
    }

    func foldKey(_ groupKey: String) -> String {
        SessionsPanelFolds.groupKey(agentId: agentId ?? "", groupKey: groupKey)
    }

    func isCollapsed(_ key: String) -> Bool {
        folds?.isCollapsed(key) ?? false
    }

    func toggleFold(_ key: String) {
        folds?.toggle(key)
    }

    /// The workspaces in use the user can drag into a new order, as the
    /// reorder view lists them; nil with fewer than two.
    var reorderSection: SessionsPanelModel.ReorderSection? {
        guard let agentId else { return nil }
        let names = SessionsTree.reorderableWorkspaces(SessionsTree.splitIdle(groups).active)
        guard names.count > 1 else { return nil }
        return SessionsPanelModel.ReorderSection(
            id: SessionsPanelModel.workspacesSectionId(agentId: agentId),
            title: "Workspaces",
            entries: names.map { SessionsPanelModel.ReorderEntry(id: $0, label: $0) }
        )
    }

    var showReorder: Bool { isReordering && reorderSection != nil }

    func setReordering(_ on: Bool) {
        isReordering = on
    }

    /// Saves the agent's workspace order after the user dragged `moved` (its
    /// workspaces that hold a session, in their new order); the others keep
    /// their places. Saves run one at a time; a failed one puts the rows back.
    func reorderWorkspaces(_ moved: [String]) {
        guard let workspacesRepository, let agentId else { return }
        let base = groups.filter(\.configured).compactMap(\.workspace)
        let names = SessionsTree.mergeWorkspaceOrder(base, moved: moved)
        guard names != base else { return }
        let save = workspaceOrderSaves.save(agentId: agentId, names: names) {
            try await workspacesRepository.reorderWorkspaces(names)
        }
        Task {
            if await save.value != nil { self.error = SessionsPanelModel.reorderFailed }
        }
    }

    func observeWorkspaces() async {
        guard let workspacesRepository else { return }
        for await list in workspacesRepository.workspaces() {
            workspaces = list
        }
    }

    func autoResumeEvents() -> AsyncStream<String> { navBroadcaster.subscribe() }

    /// Called by the screen once it has consumed the auto-resume id and
    /// navigated, so returning to the list does not replay the cached id.
    func clearAutoResume() { navBroadcaster.clearReplay() }

    /// Auto-resume reopens the last session only for a list the user is still
    /// looking at. Once the list is covered it never fires: a session the user
    /// creates from it would otherwise be pushed a second time on top of itself.
    func endAutoResume() {
        didAttemptAutoResume = true
        navBroadcaster.clearReplay()
    }

    func observeSessions() async {
        for await list in repository.sessions() {
            sessions = list
            maybeAutoResume(list)
        }
    }

    /// Re-evaluates auto-resume when the snapshot becomes agent-authoritative:
    /// on a cold start the list often arrives before the flag flips.
    func observeSessionsSynced() async {
        for await synced in repository.sessionsSyncedStates() {
            maybeAutoResume(sessions)
            // The workspaces cache is built on first use, which can be after
            // the agent's connect snapshot went by.
            if synced { await workspacesRepository?.seedIfEmpty() }
        }
    }

    func observeEndedSessionNotices() async {
        for await _ in repository.endedSessionNotices() {
            notice = "That session has ended."
            repository.clearEndedSessionNotice()
        }
    }

    func observeConnection() async {
        for await state in agentEventBus.connectionStates() {
            isReconnecting = state == .connecting
        }
    }

    /// Seeds the scan list from REST (autoscan may be unconfigured — swallow),
    /// then mirrors bus-driven updates.
    func observeScans() async {
        _ = await autoScanRepository.refresh()
        for await scans in autoScanRepository.scans() {
            activeScans = scans
        }
    }

    /// Best-effort cold-start refresh (a session of a deleted/renamed type may
    /// predate the bus connection), then mirrors push-driven updates.
    func observeCustomTypes() async {
        try? await customAgentTypesRepository.refreshCustomTypes()
        for await types in customAgentTypesRepository.types() {
            customTypeNames = Self.typeNames(types)
        }
    }

    private static func typeNames(_ types: [CustomAgentTypeDto]) -> [String: String] {
        Dictionary(types.map { ("custom_\($0.id)", $0.name) }, uniquingKeysWith: { _, last in last })
    }

    func stopScan(_ workspaceName: String) async {
        do {
            try await autoScanRepository.stopScan(workspaceName: workspaceName)
        } catch let error as APIError where error.code == 404 {
            self.error = AutoScanRepository.notRunningMessage(verb: "stop")
        } catch {
            self.error = "Failed to stop auto scan: \(String(describing: error))"
        }
    }

    func refresh() async {
        await agentEventBus.forceReconnect()
        _ = await autoScanRepository.refresh()
    }

    /// A 404 means the session is already gone, so it counts as stopped
    /// (`SessionsPanelModel` parity).
    func deleteSession(_ id: String, force: Bool, removeWorktree: Bool = false) async {
        do {
            try await repository.deleteSession(id: id, force: force, removeWorktree: removeWorktree)
        } catch let error as APIError where error.code == 404 {
        } catch {
            self.error = "Failed to stop session: \(String(describing: error))"
        }
    }

    func clearError() {
        error = nil
    }

    func clearNotice() {
        notice = nil
    }

    /// Android `maybeAutoResume`: once a real snapshot arrives, open the stored
    /// last-used session if it is still running/starting; otherwise drop the id.
    ///
    /// Gated on `sessionsSynced` so a list left over from a dropped tunnel — which
    /// can still show a session as running after the agent restarted and lost it —
    /// never resumes into a session that no longer exists.
    private func maybeAutoResume(_ list: [SessionResponse]) {
        guard !didAttemptAutoResume, repository.sessionsSynced, !list.isEmpty else { return }
        didAttemptAutoResume = true
        guard let lastId = preferencesStore.getLastUsedSessionId() else { return }
        if let session = list.first(where: { $0.session_id == lastId }),
           session.state == "running" || session.state == "starting" {
            navBroadcaster.emit(lastId)
        } else {
            preferencesStore.setLastUsedSessionId(nil)
        }
    }
}

/// Display helpers shared by the list and its cards.
enum SessionDisplay {
    /// Custom kinds prefer the wire `kind_label` snapshot (survives
    /// rename/delete of the type), then the live registry name, then a
    /// generic "Custom" (Android `sessionKindLabel` parity).
    static func kindLabel(_ session: SessionResponse, customTypeNames: [String: String]) -> String {
        switch session.kind {
        case .claude: return "Claude Code"
        case .codex: return "Codex"
        case .antigravity: return "Antigravity"
        case .opencode: return "OpenCode"
        case .copilot: return "GitHub Copilot"
        case .cursor: return "Cursor"
        case .junie: return "Junie"
        case .pi: return "Pi"
        case .autoScan: return "Auto Scan"
        case .shell: return "Terminal"
        case .custom(let raw):
            return session.kind_label ?? customTypeNames[raw] ?? "Custom"
        }
    }

    /// The terminal header's label: the live OSC title while there is one,
    /// otherwise the kind. Deliberately never falls back to the session id —
    /// the cards may show a truncated id to disambiguate a list, a single
    /// screen's header has nothing to disambiguate against.
    static func headerLabel(_ session: SessionResponse, customTypeNames: [String: String]) -> String {
        if let title = session.title, !title.isBlank { return title }
        return kindLabel(session, customTypeNames: customTypeNames)
    }

    /// How a confirm dialog names a session. Neither helper above fits: a
    /// destructive prompt must never fall back to an id, and `headerLabel`'s
    /// bare kind is too vague when the list it was raised from holds three
    /// sessions of that kind (web `sessionDialogLabel` parity).
    static func dialogLabel(_ session: SessionResponse, customTypeNames: [String: String]) -> String {
        if let title = session.title, !title.isBlank { return title }
        let kind = kindLabel(session, customTypeNames: customTypeNames)
        if let workspace = session.workspace_name, !workspace.isBlank { return "\(kind) · \(workspace)" }
        return kind
    }

    /// Web `.session-dot-*`: starting and stopping collapse to one pending tone.
    static func stateTone(_ state: String) -> PixelTone {
        switch state {
        case "running": return .ok
        case "starting", "stopping": return .accent
        case "crashed": return .danger
        default: return .muted
        }
    }

    static func attention(_ value: String?) -> (text: String, tone: PixelTone)? {
        switch value {
        case "awaiting_permission", "awaiting_os_permission":
            return ("Needs permission", .warning)
        case "turn_finished":
            return ("Ready", .ok)
        case "turn_failed":
            return ("Failed", .warning)
        case "ended":
            return ("Ended", .muted)
        default:
            return nil
        }
    }

    /// Whether the agent is mid-turn, so the row shows the spinner and the
    /// "Working" chip. `activity` is nil where the agent cannot see it (a Codex,
    /// Antigravity, OpenCode, Copilot, Cursor, Pi or Terminal PTY session, or an older agent): those rows keep
    /// the plain status square. A pending permission prompt wins — the turn is
    /// blocked on the user, not working.
    static func isWorking(_ session: SessionResponse) -> Bool {
        session.state == "running"
            && session.activity == "working"
            && session.attention != "awaiting_permission"
            && session.attention != "awaiting_os_permission"
    }

    /// Whether the agent is parked on background work (a shell, a monitor, a
    /// scheduled wakeup) that will normally resume the session by itself: not
    /// working, and not the user's move either. A pending permission prompt
    /// wins.
    static func isWaiting(_ session: SessionResponse) -> Bool {
        session.state == "running"
            && session.activity == "waiting"
            && session.attention != "awaiting_permission"
            && session.attention != "awaiting_os_permission"
    }

    /// The row's chip: "Working" while the agent is mid-turn, "Background"
    /// while it is parked on background work, otherwise the attention chip.
    /// Both outrank a standing "Ready" — that alert was for an earlier turn,
    /// and it shows again when this one ends.
    static func statusChip(_ session: SessionResponse) -> (text: String, tone: PixelTone)? {
        if isWorking(session) { return ("Working", .accent) }
        if isWaiting(session) { return ("Background", .muted) }
        return attention(session.attention)
    }

    static func canStop(_ state: String) -> Bool {
        state == "running" || state == "starting"
    }
}
