import Foundation

/// One agent's next sessions list skips its auto-resume.
///
/// A switch that opens a session or the create wizard over the new agent's
/// list claims it: the user already went into that agent's sessions, and
/// resuming on that list when they go Back would bounce them straight into a
/// session again. App-scoped and single-slot: the newest switch decides, and a
/// switch with nothing on top of the list clears it.
@MainActor
final class AutoResumeClaim {
    private var agentId: String?

    func claim(agentId: String) {
        self.agentId = agentId
    }

    func clear() {
        agentId = nil
    }

    /// True once, for the claimed agent only: the claim is spent.
    func take(agentId: String?) -> Bool {
        guard let agentId, agentId == self.agentId else { return false }
        self.agentId = nil
        return true
    }
}
