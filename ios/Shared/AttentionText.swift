import Foundation

/// The words of an attention alert. The app builds its local alerts here, and
/// the notification service extension builds the text of a push here, so a
/// push that the extension fills in reads like the local alert of the session.
enum AttentionText {
    static let fallbackLabel = "Claude session"

    /// What a chat request asks for, by its ACP tool kind. The server's
    /// `push/content.py` sends the same words over APNs.
    static let permissionPhrases: [String: String] = [
        "execute": "wants to run a command",
        "edit": "wants to edit files",
        "delete": "wants to delete files",
        "move": "wants to move files",
        "read": "wants to read files",
        "search": "wants to search files",
        "fetch": "wants to fetch from the web",
    ]

    /// `title` (non-blank) → workspace name (non-blank) → the label of the
    /// session's kind ("Codex session", …).
    static func label(title: String?, workspaceName: String?, kindLabel: String) -> String {
        if let title, !isBlank(title) { return title }
        if let workspaceName, !isBlank(workspaceName) { return workspaceName }
        return kindLabel
    }

    /// Title and body for an attention reason, or nil when the reason is absent
    /// or unknown. `toolKind` nil means no answerable request.
    static func content(
        reason: String?,
        label: String,
        toolKind: String? = nil,
        requestTitle: String? = nil,
        exitReason: String? = nil
    ) -> (title: String, body: String)? {
        switch reason {
        case "awaiting_permission":
            return ("Permission needed", permissionBody(label: label, toolKind: toolKind, requestTitle: requestTitle))
        case "awaiting_os_permission":
            return (
                "Action needed on your Mac",
                "\(label) is paused — your Mac is asking to allow file access. Approve it on the Mac to continue."
            )
        case "turn_finished":
            return ("Your move", "\(label) finished its turn — tap to continue")
        case "turn_failed":
            return ("Turn failed", "\(label) hit an error — tap to see what happened")
        case "ended":
            let suffix = exitReason.flatMap { isBlank($0) ? nil : " (\($0))" } ?? ""
            return ("Session ended\(suffix)", label)
        default:
            return nil
        }
    }

    /// How a wake notice names the session: the relay's push and another
    /// computer's alert from the account-wide event, which passes the relay.
    static let wakeLabel = "A session"

    /// The reason-only text of a wake notice, the same table as the relay's
    /// push. It reads no title, workspace, kind or exit reason.
    static func wakeContent(reason: String?, toolKind: String?) -> (title: String, body: String)? {
        if reason == "ended" { return ("Session ended", "\(wakeLabel) ended") }
        return content(reason: reason, label: wakeLabel, toolKind: toolKind)
    }

    /// "<label> wants to run a command", then the request's own title on a
    /// second line. Only a local alert has the title: no push carries it.
    static func permissionBody(label: String, toolKind: String?, requestTitle: String?) -> String {
        guard let toolKind else { return "\(label) is waiting for your approval" }
        let phrase = permissionPhrases[toolKind] ?? "is waiting for your approval"
        let title = requestTitle?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return title.isEmpty ? "\(label) \(phrase)" : "\(label) \(phrase)\n\(title)"
    }

    static func isBlank(_ text: String) -> Bool {
        text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}
