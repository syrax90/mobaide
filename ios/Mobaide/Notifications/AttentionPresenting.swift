import Foundation

/// What a delivered alert says about itself, read from its `userInfo`. An
/// APNs alert carries no `reason` or `exit_reason`; an alert posted before
/// alerts named their agent carries no `agentId`.
struct DeliveredAlert: Hashable, Sendable {
    let sessionId: String
    let agentId: String?
    let reason: String?
    let exitReason: String?
    let requestId: String?

    /// True when the alert is `agentId`'s, or names no agent: an alert of an
    /// older build, which was the connected agent's.
    func belongs(toAgent agentId: String?) -> Bool {
        self.agentId == nil || self.agentId == agentId
    }
}

/// Notification sink the `AttentionCoordinator` drives. Abstracted so the
/// coordinator's post/remove/reconcile logic is testable without a live
/// `UNUserNotificationCenter`. Live implementation: `NotificationService`.
protocol AttentionPresenting: Sendable {
    /// Post the attention notification for `session` of the connected agent.
    /// Returns whether it reached Notification Center: a drop (unmapped
    /// content, authorization undecided, teardown mid-flight) must not be
    /// remembered as surfaced, or the recovery reconcile skips it.
    @discardableResult
    func post(_ session: SessionResponse, agentId: String?) async -> Bool
    /// Post another computer's attention, shaped like the server's APNs alert
    /// so a later push for the same session replaces it. Survives an agent
    /// switch; dropped only by `removeAll()`.
    @discardableResult
    func post(_ event: SessionAttentionUserEvent) async -> Bool
    /// Remove the delivered/pending notification for a session id.
    func remove(sessionId: String)
    /// Remove the session's alert only when it names `agentId`: another
    /// computer's attention cleared there.
    func removeAlert(sessionId: String, ofAgent agentId: String) async
    /// Currently delivered alerts (for foreground reconcile and dedupe).
    func deliveredAlerts() async -> [DeliveredAlert]
    /// Request alert+sound authorization; a no-op once the user has decided.
    /// Synchronous and fire-and-forget by contract: the system prompt blocks on
    /// the user and cannot be shown at all while the app is backgrounded, so
    /// awaiting it on either of the coordinator's serial loops would hold a
    /// teardown, or a clearing `session.updated`, behind the dialog. A grant is
    /// reported back out of band, not by this call.
    func requestAuthorization()
    /// Drop the alerts of `agentId`, plus those that name no agent (agent
    /// switch or disconnect). Other computers' alerts stay.
    func removeAlerts(ofAgent agentId: String?)
    /// Drop every delivered/pending notification (cross-account teardown).
    func removeAll()
}
