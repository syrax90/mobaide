import Foundation

/// Attention reason → notification copy (port of Android
/// `AttentionNotifier.attentionContent`). The label fallback and per-reason strings
/// mirror Android byte-for-byte so both platforms alert identically.
enum AttentionContent {
    static let fallbackLabel = "Claude session"

    /// `title` (non-blank) → `project_name` (non-blank) → a label naming the
    /// session's kind ("Codex session", …).
    static func label(for session: SessionResponse) -> String {
        label(
            title: session.title,
            workspaceName: session.workspace_name,
            kind: session.kind,
            kindLabel: session.kind_label
        )
    }

    static func label(title: String?, workspaceName: String?, kind: SessionKind, kindLabel: String?) -> String {
        if let title, !title.isBlank { return title }
        if let workspaceName, !workspaceName.isBlank { return workspaceName }
        return kindFallbackLabel(kind: kind, kindLabel: kindLabel)
    }

    /// An absent `kind` decodes as `.claude`, which is right: an agent too old
    /// to send it only alerted for Claude sessions.
    static func kindFallbackLabel(_ session: SessionResponse) -> String {
        kindFallbackLabel(kind: session.kind, kindLabel: session.kind_label)
    }

    static func kindFallbackLabel(kind: SessionKind, kindLabel: String?) -> String {
        switch kind {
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
            if let name = kindLabel, !name.isBlank { return "\(name) session" }
            return "Agent session"
        }
    }

    /// Title/body for a session's `attention` reason, or nil when the reason
    /// is absent/unrecognized — in which case no notification is posted
    /// (parity with `AttentionNotifier` returning null).
    static func content(for session: SessionResponse) -> (title: String, body: String)? {
        content(
            reason: session.attention,
            label: label(for: session),
            exitReason: session.exit_reason,
            permissionBody: { permissionBody(label: $0, request: session.attention_request) }
        )
    }

    /// Copy for another computer's attention, from the slim user event. It
    /// never carries the request's title, so the body reads like the APNs
    /// alert the server sends for the same attention.
    static func content(for event: SessionAttentionUserEvent) -> (title: String, body: String)? {
        content(
            reason: event.reason,
            label: label(
                title: event.title,
                workspaceName: event.workspace_name,
                kind: event.kind ?? .claude,
                kindLabel: event.kind_label
            ),
            exitReason: event.exit_reason,
            permissionBody: { label in
                let phrase = event.request_tool_kind.flatMap { permissionPhrases[$0] }
                    ?? "is waiting for your approval"
                return "\(label) \(phrase)"
            }
        )
    }

    private static func content(
        reason: String?,
        label: String,
        exitReason: String?,
        permissionBody: (String) -> String
    ) -> (title: String, body: String)? {
        switch reason {
        case "awaiting_permission":
            return ("Permission needed", permissionBody(label))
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
            let suffix = exitReason.flatMap { $0.isBlank ? nil : " (\($0))" } ?? ""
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
