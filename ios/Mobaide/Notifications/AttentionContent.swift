import Foundation

/// Attention reason → notification copy (port of Android
/// `AttentionNotifier.attentionContent`). The label fallback and per-reason strings
/// mirror Android byte-for-byte so both platforms alert identically. The words
/// themselves live in `AttentionText`, which the notification service
/// extension shares.
enum AttentionContent {
    static let fallbackLabel = AttentionText.fallbackLabel

    /// `title` (non-blank) → `project_name` (non-blank) → a label naming the
    /// session's kind ("Codex session", …).
    static func label(for session: SessionResponse) -> String {
        AttentionText.label(
            title: session.title,
            workspaceName: session.workspace_name,
            kindLabel: kindFallbackLabel(session)
        )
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
        AttentionText.content(
            reason: session.attention,
            label: label(for: session),
            toolKind: session.attention_request?.tool_kind,
            requestTitle: session.attention_request?.title,
            exitReason: session.exit_reason
        )
    }

    /// Copy for another computer's attention, from the account-wide user
    /// event. That event passes the relay, so only its reason and tool kind
    /// are read: the text is the relay's push text for the same attention.
    static func content(for event: SessionAttentionUserEvent) -> (title: String, body: String)? {
        AttentionText.wakeContent(reason: event.reason, toolKind: event.request_tool_kind)
    }

    /// Sessions whose attention warrants a notification — the "attention set"
    /// the foreground reconcile works from, in snapshot order.
    static func attentionSessions(in sessions: [SessionResponse]) -> [SessionResponse] {
        sessions.filter { content(for: $0) != nil }
    }
}
