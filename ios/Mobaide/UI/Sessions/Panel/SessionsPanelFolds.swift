import Foundation
import Observation

/// The sessions panel's folded nodes (web `sessionsPanelStore.collapsed`): an
/// agent id, or `<agentId>/<group key>` for one of its workspace groups.
/// Everything else shows expanded. The one inverted key is `<agentId>/idle`,
/// "Other workspaces": it starts folded, so listed here means open.
/// App-scoped and persisted, so a fold
/// outlives the screen that hosts the panel and an app restart.
@MainActor
@Observable
final class SessionsPanelFolds {
    /// Enough for every agent and workspace a person keeps; older keys drop
    /// off first.
    static let maxCollapsed = 200

    /// Newest last.
    private(set) var collapsed: [String]

    @ObservationIgnored private let preferences: PreferencesStore

    init(preferences: PreferencesStore) {
        self.preferences = preferences
        collapsed = Array(preferences.getSessionsPanelCollapsed().suffix(Self.maxCollapsed))
    }

    static func groupKey(agentId: String, groupKey: String) -> String {
        "\(agentId)/\(groupKey)"
    }

    func isCollapsed(_ key: String) -> Bool {
        collapsed.contains(key)
    }

    func toggle(_ key: String) {
        if collapsed.contains(key) {
            collapsed.removeAll { $0 == key }
        } else {
            collapsed = Array((collapsed + [key]).suffix(Self.maxCollapsed))
        }
        preferences.setSessionsPanelCollapsed(collapsed)
    }

    /// Unfolds these nodes; a key that is not folded is ignored.
    func expand(_ keys: [String]) {
        let remaining = collapsed.filter { !keys.contains($0) }
        guard remaining.count != collapsed.count else { return }
        collapsed = remaining
        preferences.setSessionsPanelCollapsed(remaining)
    }
}
