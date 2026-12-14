import Foundation

/// Mirror of Android `Routes.kt` — the navigable destinations, with the
/// parameterized routes carrying their arguments as associated values
/// (no string encoding needed on iOS).
enum Route: Hashable, Sendable {
    case login
    case register
    case verifyEmail(email: String)
    case agentList
    case sessionList
    case sessionDetail(sessionId: String)
    /// The create-session wizard. With a workspace the agent lists, it opens
    /// on the mode step with that workspace chosen (the sessions drawer's "+"
    /// on a workspace).
    case createSession(workspace: String? = nil)
    /// The create-session wizard opened straight on Auto Scan config for one
    /// stored workspace (the Workspaces screen shortcut). iOS-only — Android has
    /// no equivalent entry point.
    case createAutoScan(workspaceName: String)
    case settings
    /// The connected agent's own settings: voice input and keep awake.
    case agentSettings
    case support
    case autoScanDetail(workspaceName: String)
    case connections
    case workspaces
    case gitManagement(workspaceName: String)
    /// The terminal's `⋯ → Git → Changes…` child screens, scoped to a session
    /// (Android `SESSION_GIT_CHANGES` / `SESSION_GIT_DIFF`).
    /// `commit` presents the commit sheet over the list on arrival (the
    /// terminal menu's Commit…), `sync` the Fetch / Pull / Push sheet (its
    /// Fetch / Pull / Push…), `rebase` the Rebase sheet (its Rebase…).
    case sessionGitChanges(sessionId: String, commit: Bool = false, sync: Bool = false, rebase: Bool = false)
    case sessionGitDiff(sessionId: String, path: String, scope: String, origPath: String?)
    case incompatibleServer
    case templates
    case devices
    case forgotPassword
    case resetPassword(email: String)
}
