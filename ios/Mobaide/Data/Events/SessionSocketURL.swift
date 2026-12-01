import Foundation

/// The per-session socket URL (`ws/session/{id}`, relay-rewritten),
/// re-evaluated on every (re)connect so a refreshed token is picked up.
/// Shared by terminal and chat sessions, which use the same socket.
enum SessionSocketURL {
    static func provider(
        sessionId: String,
        tokenStore: TokenStore,
        sessionManager: SessionManager
    ) -> @Sendable () async throws -> String? {
        {
            guard await sessionManager.isLoggedIn() else { return nil }
            if tokenStore.isAccessTokenExpiringSoon() {
                if await sessionManager.refresh() == .terminal { return nil }
            }
            guard let token = tokenStore.getAccessToken() else { return nil }
            guard let base = tokenStore.getRelayServerUrl() else { return nil }
            // The session ID is one encoded part of the path. One that could
            // change the shape of the path opens nothing.
            guard let agentId = tokenStore.getAgentId(),
                  let session = try? WireID.sessionPathSegment(sessionId)
            else { return nil }
            return RelayRouting.agentWebSocketURLString(
                relayServerURL: base,
                path: "ws/session/\(session)",
                agentId: agentId,
                token: token
            )
        }
    }
}
