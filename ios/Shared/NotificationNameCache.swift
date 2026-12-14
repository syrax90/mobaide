import Foundation

/// The names that the notification service extension puts into a push, for
/// one account: its computers and the sessions that the app saw. The app
/// writes one file per account in the App Group container, and the extension
/// only reads it. It never holds the text of a request or terminal output.
struct NotificationNameCache: Codable, Equatable, Sendable {
    static let maxSessions = 500

    struct Session: Codable, Equatable, Sendable {
        var agent_id: String
        var title: String?
        var workspace_name: String?
        /// The label that a local alert uses when the session has no title and
        /// no workspace ("Codex session", …).
        var kind_label: String
        /// Seconds since 1970 of the last time that the app saw the row.
        var updated_at: Double

        func sameNames(as other: Session) -> Bool {
            agent_id == other.agent_id && title == other.title
                && workspace_name == other.workspace_name && kind_label == other.kind_label
        }
    }

    /// Agent ID to computer name: the whole agent list of the account.
    var agents: [String: String] = [:]
    /// Session ID to its names.
    var sessions: [String: Session] = [:]

    /// The text of a filled-in push.
    struct Alert: Equatable, Sendable {
        let title: String
        let subtitle: String?
        let body: String
    }

    /// The text for a push with `session_id`, `agent_id` and `reason`, from the
    /// cache. Nil for a push without these keys, an unknown reason or no
    /// entry: the push then keeps the relay text. The subtitle names the
    /// computer only when the account has more than one.
    static func alert(for userInfo: [AnyHashable: Any], folder: URL) -> Alert? {
        guard
            let sessionId = userInfo["session_id"] as? String, !sessionId.isEmpty,
            let agentId = userInfo["agent_id"] as? String, NotificationNameCacheLocation.isValidName(agentId),
            let reason = userInfo["reason"] as? String,
            let found = find(sessionId: sessionId, agentId: agentId, folder: folder)
        else { return nil }
        let (cache, session) = found
        let label = AttentionText.label(
            title: session.title, workspaceName: session.workspace_name, kindLabel: session.kind_label
        )
        guard let text = AttentionText.content(
            reason: reason, label: label, toolKind: userInfo["request_tool_kind"] as? String
        ) else { return nil }
        let computer = cache.agents.count > 1 ? cache.agents[agentId] : nil
        return Alert(
            title: text.title,
            subtitle: computer.flatMap { AttentionText.isBlank($0) ? nil : $0 },
            body: text.body
        )
    }

    private static func find(sessionId: String, agentId: String, folder: URL) -> (Self, Session)? {
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: folder.path) else { return nil }
        let decoder = JSONDecoder()
        for name in names.sorted() where NotificationNameCacheLocation.userId(ofFileNamed: name) != nil {
            guard
                let data = try? Data(contentsOf: folder.appendingPathComponent(name, isDirectory: false)),
                let cache = try? decoder.decode(Self.self, from: data),
                let session = cache.sessions[sessionId], session.agent_id == agentId
            else { continue }
            return (cache, session)
        }
        return nil
    }
}

/// Where the cache files live: `<App Group container>/NotificationCache/<user ID>.json`.
/// The App Group comes from the `MobaideAppGroup` key of the Info.plist of
/// each target, which the `MOBAIDE_APP_GROUP` build setting fills in.
enum NotificationNameCacheLocation {
    static let appGroupInfoKey = "MobaideAppGroup"
    static let folderName = "NotificationCache"
    private static let fileSuffix = ".json"

    /// Nil when the build has no App Group: an unsigned simulator build, or
    /// an entitlement that the profile does not grant.
    static func folder(bundle: Bundle = .main) -> URL? {
        guard
            let group = bundle.object(forInfoDictionaryKey: appGroupInfoKey) as? String,
            !group.isEmpty, !group.contains("$("),
            let container = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group)
        else { return nil }
        return container.appendingPathComponent(folderName, isDirectory: true)
    }

    /// Nil for a user ID that cannot be a file name.
    static func file(in folder: URL, userId: String) -> URL? {
        guard isValidName(userId) else { return nil }
        return folder.appendingPathComponent(userId + fileSuffix, isDirectory: false)
    }

    /// The user ID of a cache file, or nil for any other file name.
    static func userId(ofFileNamed name: String) -> String? {
        guard name.hasSuffix(fileSuffix) else { return nil }
        let userId = String(name.dropLast(fileSuffix.count))
        return isValidName(userId) ? userId : nil
    }

    /// `[A-Za-z0-9_-]{1,64}`, the form of a user ID and of an agent ID.
    static func isValidName(_ id: String) -> Bool {
        (1...64).contains(id.utf8.count) && id.utf8.allSatisfy { byte in
            switch byte {
            case UInt8(ascii: "A")...UInt8(ascii: "Z"), UInt8(ascii: "a")...UInt8(ascii: "z"),
                 UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: "_"), UInt8(ascii: "-"):
                true
            default:
                false
            }
        }
    }
}
