import Foundation

/// One workspace group under an agent in the sessions panel.
struct SessionGroup: Equatable {
    /// Unique within one agent; the panel's rows and its folds are keyed by it.
    let key: String
    /// The workspace name, or nil for the sessions that belong to none.
    let workspace: String?
    /// The agent still has this workspace, so a session can start in it.
    let configured: Bool
    let sessions: [SessionResponse]
}

/// The sessions panel's tree under one agent: its sessions grouped by
/// workspace (web `sessionsTree.ts`, ported rule for rule so every client
/// groups a session the same way). Pure, so the rules test without a view.
enum SessionsTree {
    /// The key of the group for sessions outside every workspace.
    static let otherGroupKey = "other"

    static func groupKey(workspace: String) -> String { "w:\(workspace)" }

    /// Every workspace of the agent in its own order, each with its sessions
    /// (empty ones too, so each can start a session), then the workspaces that
    /// only sessions still name (deleted or renamed since), then the sessions
    /// outside every workspace. Sessions keep the agent's order inside a group.
    static func group(_ sessions: [SessionResponse], workspaces: [WorkspaceInfo]) -> [SessionGroup] {
        let configured = Set(workspaces.map(\.name))
        var byWorkspace: [String: [SessionResponse]] = [:]
        var other: [SessionResponse] = []
        for session in sessions {
            guard let name = workspace(of: session, among: workspaces) else {
                other.append(session)
                continue
            }
            byWorkspace[name, default: []].append(session)
        }

        var groups = workspaces.map { workspace in
            SessionGroup(
                key: groupKey(workspace: workspace.name),
                workspace: workspace.name,
                configured: true,
                sessions: byWorkspace[workspace.name] ?? []
            )
        }
        let unlisted = byWorkspace.keys
            .filter { !configured.contains($0) }
            .sorted { $0.localizedCompare($1) == .orderedAscending }
        for name in unlisted {
            groups.append(SessionGroup(
                key: groupKey(workspace: name),
                workspace: name,
                configured: false,
                sessions: byWorkspace[name] ?? []
            ))
        }
        if !other.isEmpty {
            groups.append(SessionGroup(key: otherGroupKey, workspace: nil, configured: false, sessions: other))
        }
        return groups
    }

    /// The key of the "Other workspaces" node, which holds the workspaces with
    /// no session. Folded by default, so its fold key in the fold store means
    /// the user opened it. Workspace keys start with `w:`, so it cannot clash.
    static let idleGroupKey = "idle"

    /// The tree's two parts under one agent: the workspaces where the user
    /// works now (`active`, in the tree's order) and the rest, folded under
    /// "Other workspaces" (`idle`, in the agent's order). A row that is still
    /// fading out keeps its group in `active` until it is gone.
    static func splitIdle(_ groups: [SessionGroup]) -> (active: [SessionGroup], idle: [SessionGroup]) {
        (groups.filter { !$0.sessions.isEmpty }, groups.filter(\.sessions.isEmpty))
    }

    /// The workspace names of the groups the user can drag into a new order.
    static func reorderableWorkspaces(_ groups: [SessionGroup]) -> [String] {
        groups.compactMap { $0.configured ? $0.workspace : nil }
    }

    /// The agent's whole workspace order after the user dragged some of them:
    /// the names in `moved` take the places those names held in `all`, in
    /// their new order, and every other workspace keeps its place. `PATCH
    /// /api/projects/order` takes only the complete list.
    static func mergeWorkspaceOrder(_ all: [String], moved: [String]) -> [String] {
        let known = Set(all)
        let placed = moved.filter { known.contains($0) }
        let movedSet = Set(placed)
        var next = 0
        return all.map { name in
            guard movedSet.contains(name) else { return name }
            defer { next += 1 }
            return next < placed.count ? placed[next] : name
        }
    }

    /// `workspaces` in the order a save is writing; one it does not name goes last.
    static func ordered(_ workspaces: [WorkspaceInfo], by order: [String]?) -> [WorkspaceInfo] {
        guard let order else { return workspaces }
        let rank = Dictionary(order.enumerated().map { ($1, $0) }, uniquingKeysWith: { first, _ in first })
        return workspaces.enumerated().sorted { lhs, rhs in
            let left = rank[lhs.element.name] ?? Int.max
            let right = rank[rhs.element.name] ?? Int.max
            return left != right ? left < right : lhs.offset < rhs.offset
        }.map(\.element)
    }

    /// The sessions in the order the panel shows them, for "the nearest row".
    static func displayOrder(_ groups: [SessionGroup]) -> [SessionResponse] {
        groups.flatMap(\.sessions)
    }

    /// The last segment of a folder path, for a row its group does not name.
    static func folderName(_ path: String) -> String {
        let trimmed = trimTrailingSeparators(path)
        let name = trimmed.split(omittingEmptySubsequences: false, whereSeparator: isSeparator).last
            .map(String.init) ?? trimmed
        return name.isEmpty ? path : name
    }

    /// A session started from a workspace names it, and an Auto Scan session
    /// names the workspace that owns its worktree; one started in a typed
    /// folder belongs to the deepest workspace whose folder holds it, so a path
    /// typed by hand still lands with its project.
    private static func workspace(of session: SessionResponse, among workspaces: [WorkspaceInfo]) -> String? {
        if let name = session.workspace_name, !name.isEmpty { return name }
        if let name = session.worktree_workspace, !name.isEmpty { return name }
        guard let cwd = session.cwd, !cwd.isEmpty else { return nil }
        var owner: WorkspaceInfo?
        for workspace in workspaces where holdsFolder(workspace.path, cwd) {
            if owner.map({ workspace.path.utf16.count > $0.path.utf16.count }) ?? true { owner = workspace }
        }
        return owner?.name
    }

    private static func holdsFolder(_ workspacePath: String, _ cwd: String) -> Bool {
        let base = trimTrailingSeparators(workspacePath)
        // A workspace at a filesystem root would claim every folder on the disk.
        if base.isEmpty || isDriveRoot(base) { return false }
        return cwd == base || cwd.hasPrefix(base + "/") || cwd.hasPrefix(base + "\\")
    }

    /// `C:` and the like, once its separator is trimmed.
    private static func isDriveRoot(_ path: String) -> Bool {
        let scalars = Array(path.unicodeScalars)
        guard scalars.count == 2, scalars[1] == ":" else { return false }
        return ("A"..."Z").contains(scalars[0]) || ("a"..."z").contains(scalars[0])
    }

    private static func isSeparator(_ character: Character) -> Bool {
        character == "/" || character == "\\"
    }

    private static func trimTrailingSeparators(_ path: String) -> String {
        var trimmed = Substring(path)
        while let last = trimmed.last, isSeparator(last) {
            trimmed = trimmed.dropLast()
        }
        return String(trimmed)
    }
}
