import Foundation

/// Attention reason → notification copy (port of Android
/// `AttentionNotifier.attentionContent`). The label fallback and per-reason strings
/// mirror Android byte-for-byte so both platforms alert identically.
enum AttentionContent {
    static let fallbackLabel = "Claude session"

    /// `title` (non-blank) → `project_name` (non-blank) → a label naming the
    /// session's kind ("Codex session", …).
    static func label(for session: SessionResponse) -> String {
        if let title = session.title, !title.isBlank { return title }
        if let workspaceName = session.workspace_name, !workspaceName.isBlank { return workspaceName }
        return kindFallbackLabel(session)
    }

    /// An absent `kind` decodes as `.claude`, which is right: an agent too old
    /// to send it only alerted for Claude sessions.
    static func kindFallbackLabel(_ session: SessionResponse) -> String {
        switch session.kind {
        case .claude: return fallbackLabel
        case .codex: return "Codex session"
        case .antigravity: return "Antigravity session"
        case .opencode: return "OpenCode session"
        case .copilot: return "GitHub Copilot session"
        case .cursor: return "Cursor session"
        case .junie: return "Junie session"
        case .pi: return "Pi session"
        case .autoScan: return "Auto Scan session"
        case .shell: return "Terminal session"
        case .custom:
            if let name = session.kind_label, !name.isBlank { return "\(name) session" }
            return "Agent session"
        }
    }

    /// Title/body for a session's `attention` reason, or nil when the reason
    /// is absent/unrecognized — in which case no notification is posted
    /// (parity with `AttentionNotifier` returning null).
    static func content(for session: SessionResponse) -> (title: String, body: String)? {
        let label = label(for: session)
        switch session.attention {
        case "awaiting_permission":
            return ("Permission needed", permissionBody(label: label, request: session.attention_request))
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
            let suffix = session.exit_reason.flatMap { $0.isBlank ? nil : " (\($0))" } ?? ""
            return ("Session ended\(suffix)", label)
        default:
            return nil
        }
    }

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

    /// "<label> wants to run a command", then the request's own title on a
    /// second line. A local alert only: an APNs alert never carries the title.
    static func permissionBody(label: String, request: AttentionRequest?) -> String {
        guard let request else { return "\(label) is waiting for your approval" }
        let phrase = permissionPhrases[request.tool_kind] ?? "is waiting for your approval"
        let title = request.title.trimmingCharacters(in: .whitespacesAndNewlines)
        return title.isEmpty ? "\(label) \(phrase)" : "\(label) \(phrase)\n\(title)"
    }

    /// Sessions whose attention warrants a notification — the "attention set"
    /// the foreground reconcile works from, in snapshot order.
    static func attentionSessions(in sessions: [SessionResponse]) -> [SessionResponse] {
        sessions.filter { content(for: $0) != nil }
    }
}
