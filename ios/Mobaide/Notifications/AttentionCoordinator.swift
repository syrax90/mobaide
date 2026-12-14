import Foundation

/// Drives local notifications off the agent event bus (port of the delivery
/// loop in Android `SessionEventService`): a `session.attention` one-shot
/// posts, a `session.updated` that clears attention removes. On foreground it
/// reconciles a fresh REST snapshot against `AttentionSeenStore` so events
/// missed while the app was suspended still surface exactly once — iOS has no
/// foreground-service equivalent to keep the socket alive. Mirrors
/// `SessionRepository`'s subscribe-before-the-bus-starts pattern.
///
/// Every other paired computer alerts from the user-events channel instead:
/// while that socket is live the relay sends this device no APNs push, so the
/// app must post those alerts itself, and removes them on the channel's
/// `session.attention_cleared`. One source per computer, so nothing alerts
/// twice.
@MainActor
final class AttentionCoordinator {
    /// A second delivery of one attention of another computer within this
    /// window does not ring again: two relay tunnels of one agent for a
    /// moment. The only dedupe for those alerts.
    static let recentWindow: TimeInterval = 5
    private static let recentCap = 128

    private let eventStream: @Sendable () -> AsyncStream<AgentEvent>
    private let otherAttentions: @Sendable () -> AsyncStream<AttentionUserEvent>
    private let authStates: @Sendable () -> AsyncStream<AuthState>
    private let presenter: any AttentionPresenting
    private let snapshot: @Sendable () async throws -> [SessionResponse]
    private let seen: AttentionSeenStore
    private let connectedAgentId: () -> String?
    private let now: () -> Date

    private var eventSubscription: Task<Void, Never>?
    private var otherSubscription: Task<Void, Never>?
    private var authSubscription: Task<Void, Never>?
    private var reconcileTask: Task<Void, Never>?
    private var didRequestAuthorization = false
    private var latestAuthState: AuthState?
    /// The agent of the last `.fullyConnected`: whose alerts an agent switch
    /// removes, read before the switch rewrites the stored agent id.
    private var lastConnectedAgentId: String?
    private var recentOtherAlerts: [DeliveredAlert: Date] = [:]
    /// The connected agent's last full session list.
    private var lastListed: (agentId: String?, sessionIds: Set<String>)?

    init(
        eventStream: @escaping @Sendable () -> AsyncStream<AgentEvent>,
        otherAttentions: @escaping @Sendable () -> AsyncStream<AttentionUserEvent> = {
            AsyncStream { $0.finish() }
        },
        authStates: @escaping @Sendable () -> AsyncStream<AuthState>,
        presenter: any AttentionPresenting,
        snapshot: @escaping @Sendable () async throws -> [SessionResponse],
        seen: AttentionSeenStore,
        connectedAgentId: @escaping () -> String? = { nil },
        now: @escaping () -> Date = Date.init
    ) {
        self.eventStream = eventStream
        self.otherAttentions = otherAttentions
        self.authStates = authStates
        self.presenter = presenter
        self.snapshot = snapshot
        self.seen = seen
        self.connectedAgentId = connectedAgentId
        self.now = now
    }

    /// Idempotent. Subscribe before `AgentEventBus.start()` so the snapshot
    /// the bus re-pushes on connect is not missed (events have no replay).
    func start() {
        guard eventSubscription == nil else { return }
        let events = eventStream()
        eventSubscription = Task { [weak self] in
            for await event in events {
                await self?.apply(event)
            }
        }
        let others = otherAttentions()
        otherSubscription = Task { [weak self] in
            for await event in others {
                await self?.applyOther(event)
            }
        }
        let states = authStates()
        authSubscription = Task { [weak self] in
            for await state in states {
                await self?.handleAuth(state)
            }
        }
    }

    private func apply(_ event: AgentEvent) async {
        switch event {
        case .sessionAttention(let session):
            // The event and auth loops are independent tasks: a buffered
            // attention event processed after an agent-leave teardown must not
            // re-post the previous agent's alert. (nil = no auth observed yet →
            // the event itself implies a live connection, so post.)
            if let latest = latestAuthState, latest != .fullyConnected { return }
            // Remembering a live alert is what stops the next foreground
            // reconcile from re-posting it once the user dismisses it.
            if await presenter.post(session, agentId: currentAgentId) { seen.record(session) }
        case .sessionUpdated(let session) where session.attention == nil:
            presenter.remove(sessionId: session.session_id)
            seen.forget(sessionId: session.session_id)
        case .sessionsChanged(let sessions):
            await removeAlertsOfRemovedSessions(sessions)
        default:
            break
        }
    }

    /// A removed session sends no `session.updated`; the next full list just
    /// leaves it out. Compared only with the last list of the same agent. Only
    /// alerts that name that agent go: a late list of the previous agent may
    /// be read as this one's, and must not remove another computer's alert.
    private func removeAlertsOfRemovedSessions(_ sessions: [SessionResponse]) async {
        let agentId = currentAgentId
        let listed = Set(sessions.map(\.session_id))
        let previous = lastListed.flatMap { $0.agentId == agentId ? $0.sessionIds : nil } ?? []
        lastListed = (agentId, listed)
        for sessionId in previous.subtracting(listed) {
            if let agentId {
                await presenter.removeAlert(sessionId: sessionId, ofAgent: agentId)
            } else {
                presenter.remove(sessionId: sessionId)
            }
            seen.forget(sessionId: sessionId)
        }
    }

    /// The connected agent, as the last `.fullyConnected` saw it.
    private var currentAgentId: String? {
        lastConnectedAgentId ?? connectedAgentId()
    }

    /// Another computer's attention from the user-events channel. The
    /// connected agent's own attention is skipped: `AgentEventBus` covers it,
    /// with the request title, and clears it.
    private func applyOther(_ event: AttentionUserEvent) async {
        switch event {
        case .raised(let attention):
            await applyOtherRaised(attention)
        case .cleared(let agentId, let sessionId):
            await applyOtherCleared(agentId: agentId, sessionId: sessionId)
        }
    }

    private func applyOtherRaised(_ event: SessionAttentionUserEvent) async {
        guard shouldPostOther(event) else { return }
        let key = event.alert
        let time = now()
        recentOtherAlerts = recentOtherAlerts.filter { time.timeIntervalSince($0.value) < Self.recentWindow }
        // Only a short window, never a lasting memory or the delivered set: a
        // clear can be lost (a tunnel down, an older agent or relay sends none),
        // and either would then mute that session's next alert of the same reason.
        if recentOtherAlerts[key] != nil { return }
        guard await presenter.post(event) else { return }
        // The auth loop may have run while the post waited: a sign-out, or a
        // connect to this very agent.
        guard shouldPostOther(event) else {
            switch latestAuthState {
            case .unauthenticated?, .incompatibleServer?:
                // `removeAll()` may have run before this add landed.
                presenter.remove(sessionId: event.session_id)
            default:
                break
            }
            return
        }
        if recentOtherAlerts.count >= Self.recentCap,
           let oldest = recentOtherAlerts.min(by: { $0.value < $1.value })?.key {
            recentOtherAlerts.removeValue(forKey: oldest)
        }
        recentOtherAlerts[key] = time
        // Switching to that computer later must not post this attention again.
        seen.record(agentId: event.agent_id, sessionId: event.session_id, reason: event.reason, exitReason: event.exit_reason)
    }

    /// The attention cleared on that computer: answered there or elsewhere, or
    /// the session is gone. Its next alert rings again, even within the window.
    /// The connected agent's own clear is skipped: one arriving here after its
    /// socket posted the next alert would remove that alert.
    private func applyOtherCleared(agentId: String, sessionId: String) async {
        guard isOtherComputer(agentId) else { return }
        recentOtherAlerts = recentOtherAlerts.filter { $0.key.agentId != agentId || $0.key.sessionId != sessionId }
        seen.forget(agentId: agentId, sessionId: sessionId)
        await presenter.removeAlert(sessionId: sessionId, ofAgent: agentId)
    }

    private func shouldPostOther(_ event: SessionAttentionUserEvent) -> Bool {
        isOtherComputer(event.agent_id)
    }

    private func isOtherComputer(_ agentId: String) -> Bool {
        switch latestAuthState {
        case .unauthenticated?, .incompatibleServer?:
            return false
        case .fullyConnected?, nil:
            return agentId != currentAgentId
        case .userOnly?:
            return true
        }
    }

    /// Authorization + agent-scoped notification lifecycle, driven by the auth
    /// state. On reaching `.fullyConnected`: request notification authorization
    /// once — off this loop, because the system prompt blocks on the user and
    /// this loop is serial, so awaiting it would hold a teardown state behind
    /// the dialog — then reconcile, so attention that accrued while the app wasn't
    /// running (a cold launch after iOS killed a suspended app) or while the
    /// agent was disconnected is posted, since the `.active` path only
    /// reconciles a background→foreground resume and the connect snapshot
    /// (`sessions.changed`) is ignored here. An agent disconnect, switch or
    /// takeover leaving `.fullyConnected` drops that agent's alerts, whose
    /// attention the next reconcile of that agent baselines again; other
    /// computers' alerts stay, since each names its agent and a tap switches to
    /// it. Sign-out and an incompatible server drop every alert. A `.userOnly`
    /// seen while still connecting (cold start, not a downgrade) keeps any
    /// cross-launch alerts.
    private func handleAuth(_ state: AuthState) async {
        let previous = latestAuthState
        latestAuthState = state
        switch state {
        case .fullyConnected:
            lastConnectedAgentId = connectedAgentId()
            if !didRequestAuthorization {
                didRequestAuthorization = true
                // Synchronous: started in this same loop turn, so a teardown
                // can never interleave and leave a prompt opening after it.
                presenter.requestAuthorization()
            }
            // Reconcile off the serial auth loop so a subsequent teardown state
            // (logout / agent switch) isn't blocked behind the network snapshot.
            reconcileCancellable()
        case .userOnly:
            // An agent switch keeps the surfaced-attention memory: those
            // alerts were genuinely shown, and re-selecting the agent must not
            // replay them.
            if previous == .fullyConnected {
                reconcileTask?.cancel()
                presenter.removeAlerts(ofAgent: lastConnectedAgentId)
            }
            lastConnectedAgentId = nil
        case .unauthenticated, .incompatibleServer:
            // Other computers' alerts can show from `.userOnly` too.
            if previous == .fullyConnected || previous == .userOnly || state == .unauthenticated {
                reconcileTask?.cancel()
                presenter.removeAll()
                recentOtherAlerts.removeAll()
                // Sign-out drops the surfaced-attention memory with the account.
                if state == .unauthenticated { seen.clearAll() }
            }
            lastConnectedAgentId = nil
        }
    }

    /// Called when the user grants notification authorization, from whichever
    /// request happened to be in flight — the one this coordinator makes on
    /// connect, or a retry `post` starts on finding `.notDetermined`. `post`
    /// drops alerts outright while authorization is undecided, so reconciling
    /// here is what recovers them; sourcing that from a fresh snapshot means
    /// attention resolved while the prompt was up is simply absent rather than
    /// posted late. Ignored once the agent connection is gone: a prompt answered
    /// after a logout or agent switch must not re-post the previous agent's
    /// alerts past `removeAll()`.
    func authorizationGranted() {
        guard latestAuthState == .fullyConnected else { return }
        reconcileCancellable()
    }

    /// Run a reconcile through the single cancellable slot, superseding any
    /// in-flight one, so an agent-leave teardown's `reconcileTask?.cancel()`
    /// reaches it — used by both the connect path and the foreground resume.
    func reconcileCancellable() {
        reconcileTask?.cancel()
        reconcileTask = Task { [weak self] in await self?.reconcile() }
    }

    /// Foreground reconciliation of the snapshot-derived attention set against
    /// what this device has already surfaced: post the instances it has not,
    /// and remove alerts whose attention is gone.
    ///
    /// The snapshot carries *latched* attention — the agent clears it only on a
    /// client PTY write or a `UserPromptSubmit`, so a session nobody answers
    /// reports the same reason indefinitely. Which is why "already shown" is
    /// answered by `AttentionSeenStore` and not by the delivered set: the user
    /// tapping or swiping the alert empties Notification Center, and reading
    /// only that would re-post the same stale alert on every app open.
    func reconcile() async {
        // Read the delivered set BEFORE the REST snapshot: a live
        // `.sessionAttention` that posts during the snapshot await would
        // otherwise appear "delivered but absent from the older attention set"
        // and be wrongly removed by the removal loop below.
        // Only this agent's alerts: another computer's session is never in
        // this snapshot, and its alert must not read as "attention gone".
        let agentId = currentAgentId
        let delivered = Set(
            await presenter.deliveredAlerts()
                .filter { $0.belongs(toAgent: agentId) }
                .map(\.sessionId)
        )
        guard let sessions = try? await snapshot() else { return }
        // A teardown may have cancelled this reconcile while the snapshot was in
        // flight — don't resurrect the previous agent's alerts after removeAll().
        if Task.isCancelled { return }
        let attentionSessions = AttentionContent.attentionSessions(in: sessions)
        let attentionSet = Set(attentionSessions.map(\.session_id))
        // Attention cleared while this device was away leaves no event to
        // observe, so the snapshot is the only place that re-arms the session.
        seen.retain(sessionIds: attentionSet)
        if seen.isBaselined {
            for session in attentionSessions {
                // Deliberately not recorded as surfaced: an APNs push leaves no
                // local record and its identifier is the session id, so this
                // alert may be an older instance's — muting on it would suppress
                // an instance this device never rendered.
                if delivered.contains(session.session_id) { continue }
                if seen.hasSurfaced(session) { continue }
                // Re-check per iteration: a teardown landing mid-loop must not
                // keep posting the previous agent's alerts after removeAll() ran.
                if Task.isCancelled { return }
                if await presenter.post(session, agentId: agentId) { seen.record(session) }
            }
        } else {
            // First reconcile for this agent: adopt the current state as the
            // baseline rather than replaying history. A device with no record
            // has missed nothing it can act on, and everything latched is
            // already visible in the session list of the app just opened.
            seen.adoptBaseline(attentionSessions)
        }
        // Attention resolved elsewhere, or the session was deleted. A
        // still-listed `ended` session keeps attention=="ended" and stays in
        // the attention set; only a session deleted server-side before its
        // "ended" alert was seen is cleared here, which is acceptable.
        for sessionId in delivered.subtracting(attentionSet) {
            presenter.remove(sessionId: sessionId)
        }
    }
}
