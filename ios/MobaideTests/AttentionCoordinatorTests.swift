import XCTest
@testable import Mobaide

@MainActor
final class AttentionCoordinatorTests: XCTestCase {
    private var suiteName: String!
    private var defaults: UserDefaults!
    private var seen: AttentionSeenStore!

    override func setUp() {
        super.setUp()
        suiteName = "attention-coordinator-\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suiteName)
        seen = AttentionSeenStore(
            preferences: PreferencesStore(defaults: defaults),
            agentKey: { "agent-1" }
        )
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suiteName)
        super.tearDown()
    }

    /// The stored agent id and the clock, which a test moves between steps.
    private final class Environment {
        var agentId: String? = "agent-1"
        var now = Date(timeIntervalSince1970: 1_000_000)
    }

    private func makeCoordinator(
        presenter: FakeAttentionPresenter,
        events: AsyncStream<AgentEvent> = AsyncStream { $0.finish() },
        others: AsyncStream<AttentionUserEvent> = AsyncStream { $0.finish() },
        authStates: AsyncStream<AuthState> = AsyncStream { $0.finish() },
        snapshot: @escaping @Sendable () async throws -> [SessionResponse] = { [] },
        environment: Environment = Environment()
    ) -> AttentionCoordinator {
        AttentionCoordinator(
            eventStream: { events },
            otherAttentions: { others },
            authStates: { authStates },
            presenter: presenter,
            snapshot: snapshot,
            seen: seen,
            connectedAgentId: { environment.agentId },
            now: { environment.now }
        )
    }

    private func seenStore(agent: String) -> AttentionSeenStore {
        AttentionSeenStore(preferences: PreferencesStore(defaults: defaults), agentKey: { agent })
    }

    /// Put the agent past its first reconcile, so posting is driven by the
    /// seen-set rather than suppressed by the baseline branch (covered on its
    /// own in `AttentionCoordinatorSeenTests`).
    private func markBaselineTaken() {
        seen.adoptBaseline([])
    }

    func testSessionAttentionPostsWithSessionId() async {
        let presenter = FakeAttentionPresenter()
        let (events, continuation) = AsyncStream.makeStream(of: AgentEvent.self)
        let coordinator = makeCoordinator(presenter: presenter, events: events)
        coordinator.start()
        continuation.yield(.sessionAttention(makeSessionResponse(id: "s1", attention: "turn_finished")))
        continuation.finish()
        await waitUntil { presenter.postedIds == ["s1"] }
        XCTAssertEqual(presenter.postedIds, ["s1"])
        XCTAssertTrue(presenter.removed.isEmpty)
    }

    func testSessionUpdatedClearedRemoves() async {
        let presenter = FakeAttentionPresenter()
        let (events, continuation) = AsyncStream.makeStream(of: AgentEvent.self)
        let coordinator = makeCoordinator(presenter: presenter, events: events)
        coordinator.start()
        continuation.yield(.sessionUpdated(makeSessionResponse(id: "s1", attention: nil)))
        continuation.finish()
        await waitUntil { presenter.removed == ["s1"] }
        XCTAssertEqual(presenter.removed, ["s1"])
        XCTAssertTrue(presenter.posted.isEmpty)
    }

    func testReconcilePostsMissingAndRemovesStale() async {
        // A (snapshot attention set) = {a, c}; B (delivered) = {c, d}.
        markBaselineTaken()
        let presenter = FakeAttentionPresenter(delivered: ["c", "d"])
        let coordinator = makeCoordinator(
            presenter: presenter,
            snapshot: {
                [
                    makeSessionResponse(id: "a", attention: "awaiting_permission"),
                    makeSessionResponse(id: "c", attention: "ended"),
                    makeSessionResponse(id: "e", attention: nil),
                ]
            }
        )
        await coordinator.reconcile()
        XCTAssertEqual(presenter.postedIds, ["a"], "post A\\B")
        XCTAssertEqual(presenter.removed, ["d"], "remove B\\A")
    }

    func testAuthorizationRequestedOnceOnFirstFullyConnected() async {
        let presenter = FakeAttentionPresenter()
        let (authStates, continuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, authStates: authStates)
        coordinator.start()
        continuation.yield(.userOnly)
        continuation.yield(.fullyConnected)
        continuation.yield(.userOnly)
        continuation.yield(.fullyConnected)
        continuation.finish()
        await waitUntil { presenter.authRequestCount >= 1 }
        // Allow any wrongly duplicated request to surface before asserting once.
        await waitUntil(timeout: .milliseconds(200)) { false }
        XCTAssertEqual(presenter.authRequestCount, 1)
    }

    func testAuthorizationGrantReconcilesToRecoverDroppedAlerts() async {
        // `post` drops alerts while authorization is undecided, so a grant is
        // what recovers them — and it arrives from whichever request won, not
        // only the one made on connect.
        let presenter = FakeAttentionPresenter()
        let snapshotCount = Counter()
        let (authStates, continuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(
            presenter: presenter,
            authStates: authStates,
            snapshot: { snapshotCount.increment(); return [] }
        )
        coordinator.start()
        continuation.yield(.fullyConnected)
        await waitUntil { snapshotCount.value == 1 }
        coordinator.authorizationGranted()
        await waitUntil { snapshotCount.value == 2 }
        XCTAssertEqual(snapshotCount.value, 2, "a grant reconciles to recover dropped alerts")
        continuation.finish()
    }

    func testAuthorizationGrantAfterTeardownDoesNotReconcile() async {
        // Answering the prompt after a logout / agent switch must not resurrect
        // the previous agent's alerts past `removeAll()`.
        let presenter = FakeAttentionPresenter()
        let snapshotCount = Counter()
        let (authStates, continuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(
            presenter: presenter,
            authStates: authStates,
            snapshot: { snapshotCount.increment(); return [] }
        )
        coordinator.start()
        continuation.yield(.fullyConnected)
        await waitUntil { snapshotCount.value == 1 }
        continuation.yield(.userOnly)
        await waitUntil { presenter.removedAgents.count == 1 }
        coordinator.authorizationGranted()
        await waitUntil(timeout: .milliseconds(200)) { false }
        XCTAssertEqual(snapshotCount.value, 1, "no reconcile once the agent connection is gone")
        continuation.finish()
    }

    func testReconcileSkipsWhenSnapshotFails() async {
        // A transient REST failure must not be read as an empty attention set;
        // otherwise reconcile would remove every delivered notification.
        struct SnapshotFailure: Error {}
        markBaselineTaken()
        let presenter = FakeAttentionPresenter(delivered: ["c", "d"])
        let coordinator = makeCoordinator(
            presenter: presenter,
            snapshot: { throw SnapshotFailure() }
        )
        await coordinator.reconcile()
        XCTAssertTrue(presenter.posted.isEmpty, "no posts on a failed snapshot")
        XCTAssertTrue(presenter.removed.isEmpty, "delivered notifications survive a failed snapshot")
    }

    func testSessionsChangedNeverPostsOrRemoves() async {
        // Android parity: a sessions.changed list refresh never raises an
        // alert, even when its sessions carry an attention reason.
        let presenter = FakeAttentionPresenter()
        let (events, continuation) = AsyncStream.makeStream(of: AgentEvent.self)
        let coordinator = makeCoordinator(presenter: presenter, events: events)
        coordinator.start()
        continuation.yield(.sessionsChanged([makeSessionResponse(id: "listed", attention: "awaiting_permission")]))
        continuation.yield(.sessionAttention(makeSessionResponse(id: "posted", attention: "turn_finished")))
        continuation.finish()
        await waitUntil { presenter.postedIds == ["posted"] }
        XCTAssertEqual(presenter.postedIds, ["posted"])
        XCTAssertTrue(presenter.removed.isEmpty)
    }

    func testSessionMissingFromTheNextListLosesItsAlert() async {
        // A removed session sends no session.updated: only the next full list
        // of the same agent shows that it is gone.
        markBaselineTaken()
        let presenter = FakeAttentionPresenter()
        let (events, continuation) = AsyncStream.makeStream(of: AgentEvent.self)
        let coordinator = makeCoordinator(presenter: presenter, events: events)
        coordinator.start()
        let gone = makeSessionResponse(id: "gone", attention: "turn_finished")
        continuation.yield(.sessionsChanged([gone, makeSessionResponse(id: "kept", attention: "turn_finished")]))
        continuation.yield(.sessionAttention(gone))
        continuation.yield(.sessionsChanged([makeSessionResponse(id: "kept", attention: "turn_finished")]))
        continuation.finish()
        await waitUntil { !presenter.removedOther.isEmpty }

        XCTAssertEqual(presenter.removedOther, [OtherAlert(agentId: "agent-1", sessionId: "gone")])
        XCTAssertTrue(presenter.removed.isEmpty, "only the alert that names this agent")
        XCTAssertFalse(seen.hasSurfaced(gone), "a later session of that id may alert again")
    }

    /// Connected to agent-1, which listed `listed`, then switched to agent-2.
    private func connectListAndSwitch(
        listed: [String]
    ) async -> (AttentionCoordinator, FakeAttentionPresenter, AsyncStream<AgentEvent>.Continuation, AsyncStream<AuthState>.Continuation) {
        let presenter = FakeAttentionPresenter()
        let environment = Environment()
        let (events, eventContinuation) = AsyncStream.makeStream(of: AgentEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(
            presenter: presenter, events: events, authStates: authStates, environment: environment
        )
        coordinator.start()
        authContinuation.yield(.fullyConnected)
        await waitUntil { presenter.authRequestCount == 1 }
        eventContinuation.yield(.sessionsChanged(listed.map { makeSessionResponse(id: $0, attention: "turn_finished") }))
        // A marker: once it is removed, the list before it was applied.
        eventContinuation.yield(.sessionUpdated(makeSessionResponse(id: "mark-1", attention: nil)))
        await waitUntil { presenter.removed == ["mark-1"] }
        environment.agentId = "agent-2"
        authContinuation.yield(.userOnly)
        await waitUntil { presenter.removedAgents.count == 1 }
        return (coordinator, presenter, eventContinuation, authContinuation)
    }

    func testTheFirstListAfterAnAgentSwitchRemovesNothing() async {
        // The new agent's list does not hold the previous agent's sessions;
        // read as removals, it would take alerts that are not the new agent's.
        let (coordinator, presenter, events, auth) = await connectListAndSwitch(listed: ["s1"])

        events.yield(.sessionsChanged([makeSessionResponse(id: "s2", attention: nil)]))
        events.yield(.sessionUpdated(makeSessionResponse(id: "mark-2", attention: nil)))
        await waitUntil { presenter.removed.count == 2 }

        XCTAssertEqual(presenter.removed, ["mark-1", "mark-2"])
        XCTAssertTrue(presenter.removedOther.isEmpty)
        withExtendedLifetime(coordinator) {}
        events.finish()
        auth.finish()
    }

    func testALateListOfThePreviousAgentNeverRemovesItsAlerts() async {
        // Read as the new agent's, the late list makes its sessions look
        // removed from the next one. iOS names every alert by session id alone,
        // so only an alert that names the new agent may go.
        let (coordinator, presenter, events, auth) = await connectListAndSwitch(listed: ["s1"])

        events.yield(.sessionsChanged([makeSessionResponse(id: "s1", attention: "turn_finished")]))
        events.yield(.sessionsChanged([makeSessionResponse(id: "s2", attention: nil)]))
        events.yield(.sessionUpdated(makeSessionResponse(id: "mark-2", attention: nil)))
        await waitUntil { presenter.removed.count == 2 }

        XCTAssertEqual(presenter.removed, ["mark-1", "mark-2"], "never by session id alone")
        XCTAssertTrue(presenter.removedOther.allSatisfy { $0.agentId == "agent-2" })
        withExtendedLifetime(coordinator) {}
        events.finish()
        auth.finish()
    }

    func testUnauthenticatedClearsAllDeliveredNotifications() async {
        // Logout drops every alert so the next account never sees the previous
        // user's session titles (cross-account isolation).
        let presenter = FakeAttentionPresenter()
        let (authStates, continuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, authStates: authStates)
        coordinator.start()
        continuation.yield(.unauthenticated)
        continuation.finish()
        await waitUntil { presenter.removeAllCount == 1 }
        XCTAssertEqual(presenter.removeAllCount, 1)
    }

    func testAgentSwitchRemovesOnlyThePreviousAgentsAlerts() async {
        // Agent-scoped teardown: dropping from .fullyConnected to .userOnly
        // (agent disconnect/switch) clears the previous agent's alerts so they
        // can't deep-link into a session the next agent can't resolve. Other
        // computers' alerts stay. The agent is the one seen on connect: the
        // switch rewrites the stored id before the teardown state arrives.
        let presenter = FakeAttentionPresenter()
        let environment = Environment()
        let (authStates, continuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, authStates: authStates, environment: environment)
        coordinator.start()
        continuation.yield(.fullyConnected)
        await waitUntil { presenter.authRequestCount == 1 }
        environment.agentId = "agent-2"
        continuation.yield(.userOnly)
        continuation.finish()
        await waitUntil { presenter.removedAgents.count == 1 }
        XCTAssertEqual(presenter.removedAgents, ["agent-1"])
        XCTAssertEqual(presenter.removeAllCount, 0, "an agent switch keeps other computers' alerts")
    }

    func testReconcilesOnFullyConnected() async {
        // Cold launch / agent (re)connect: reaching .fullyConnected reconciles
        // so attention missed while the app wasn't running is posted (the
        // connect snapshot arrives as sessions.changed, which is ignored).
        markBaselineTaken()
        let presenter = FakeAttentionPresenter()
        let (authStates, continuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(
            presenter: presenter,
            authStates: authStates,
            snapshot: { [makeSessionResponse(id: "x", attention: "awaiting_permission")] }
        )
        coordinator.start()
        continuation.yield(.fullyConnected)
        continuation.finish()
        await waitUntil { presenter.postedIds == ["x"] }
        XCTAssertEqual(presenter.postedIds, ["x"])
    }

    func testReconcileReadsDeliveredBeforeSnapshot() async {
        // A live .sessionAttention posting during the snapshot await must not be
        // removed by the B\A loop: reconcile samples delivered before the
        // snapshot, so a notification posted mid-snapshot is not yet in B.
        markBaselineTaken()
        let presenter = FakeAttentionPresenter(delivered: [])
        let coordinator = makeCoordinator(
            presenter: presenter,
            snapshot: {
                presenter.setDelivered(["live"])
                return [makeSessionResponse(id: "a", attention: "awaiting_permission")]
            }
        )
        await coordinator.reconcile()
        XCTAssertFalse(presenter.removed.contains("live"), "a mid-snapshot live post must survive reconcile")
        XCTAssertEqual(presenter.postedIds, ["a"])
    }

    func testTeardownDuringReconcileIsNotBlockedAndDoesNotReLeak() async {
        // A logout/agent-switch arriving while reconcile's snapshot is in flight
        // must not block behind it (removeAll runs promptly), and the cancelled
        // reconcile must not re-post the previous agent's alerts.
        markBaselineTaken()
        let presenter = FakeAttentionPresenter()
        let (authStates, continuation) = AsyncStream.makeStream(of: AuthState.self)
        let gate = AsyncGate()
        let coordinator = makeCoordinator(
            presenter: presenter,
            authStates: authStates,
            snapshot: {
                await gate.wait()
                return [makeSessionResponse(id: "old-agent", attention: "awaiting_permission")]
            }
        )
        coordinator.start()
        continuation.yield(.fullyConnected)  // spawns reconcile; it blocks on the gate
        continuation.yield(.userOnly)         // teardown: cancels reconcile + removeAll
        continuation.finish()
        await waitUntil { presenter.removedAgents.count == 1 }
        XCTAssertEqual(presenter.removedAgents.count, 1, "teardown must not wait on the gated snapshot")
        gate.open()
        await waitUntil(timeout: .milliseconds(300)) { !presenter.postedIds.isEmpty }
        XCTAssertTrue(presenter.postedIds.isEmpty, "a cancelled reconcile must not re-post after teardown")
    }

    func testBufferedAttentionAfterTeardownIsNotPosted() async {
        // The event loop and auth loop are independent tasks: an attention event
        // processed after an agent-leave teardown must not re-post a stale alert.
        let presenter = FakeAttentionPresenter()
        let (events, eventContinuation) = AsyncStream.makeStream(of: AgentEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, events: events, authStates: authStates)
        coordinator.start()
        authContinuation.yield(.fullyConnected)
        authContinuation.yield(.userOnly)  // agent leaves; latestAuthState = .userOnly
        authContinuation.finish()
        await waitUntil { presenter.removedAgents.count == 1 }
        eventContinuation.yield(.sessionAttention(makeSessionResponse(id: "stale", attention: "turn_finished")))
        eventContinuation.finish()
        await waitUntil(timeout: .milliseconds(300)) { !presenter.postedIds.isEmpty }
        XCTAssertTrue(presenter.postedIds.isEmpty, "attention after agent-leave must not post")
    }

    // MARK: - Other computers' attention

    func testOtherComputersAttentionPostsAndTheConnectedAgentsIsSkipped() async {
        // The connected agent's attention comes from AgentEventBus with the
        // request title; posting the user-event copy too would ring twice.
        let presenter = FakeAttentionPresenter()
        seenStore(agent: "agent-2").adoptBaseline([])
        let (others, otherContinuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others, authStates: authStates)
        coordinator.start()
        authContinuation.yield(.fullyConnected)
        await waitUntil { presenter.authRequestCount == 1 }

        otherContinuation.yield(.raised(makeOtherAttention(agentId: "agent-1", sessionId: "own")))
        otherContinuation.yield(.raised(makeOtherAttention(agentId: "agent-2", sessionId: "s9")))
        await waitUntil { presenter.postedOther.count == 1 }

        XCTAssertEqual(presenter.postedOther.map(\.session_id), ["s9"])
        let posted = makeSessionResponse(id: "s9", attention: "turn_finished")
        XCTAssertTrue(
            seenStore(agent: "agent-2").hasSurfaced(posted),
            "switching to that computer must not post the same attention again"
        )
        XCTAssertFalse(seen.hasSurfaced(posted), "recorded in the other computer's bucket only")
        otherContinuation.finish()
        authContinuation.finish()
    }

    func testOtherAttentionLeavesAnUnbaselinedComputerAlone() async {
        // That computer's first reconcile adopts every latched attention
        // anyway; a record here would only make a bucket no reconcile prunes.
        let presenter = FakeAttentionPresenter()
        let (others, continuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others)
        coordinator.start()

        continuation.yield(.raised(makeOtherAttention(agentId: "agent-2", sessionId: "s9")))
        continuation.finish()
        await waitUntil { presenter.postedOther.count == 1 }

        let other = seenStore(agent: "agent-2")
        XCTAssertFalse(other.hasSurfaced(makeSessionResponse(id: "s9", attention: "turn_finished")))
        XCTAssertFalse(other.isBaselined, "the first reconcile of that computer still takes its baseline")
    }

    func testSignOutWhileThePostWaitsRecordsNothing() async {
        seenStore(agent: "agent-2").adoptBaseline([])
        let presenter = FakeAttentionPresenter()
        let gate = AsyncGate()
        presenter.setOtherPostGate(gate)
        let (others, otherContinuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others, authStates: authStates)
        coordinator.start()
        authContinuation.yield(.fullyConnected)
        await waitUntil { presenter.authRequestCount == 1 }

        otherContinuation.yield(.raised(makeOtherAttention(agentId: "agent-2", sessionId: "s9")))
        await waitUntil { presenter.postedOther.count == 1 }
        authContinuation.yield(.unauthenticated)
        await waitUntil { presenter.removeAllCount == 1 }
        // The next account's first reconcile of that computer.
        seenStore(agent: "agent-2").adoptBaseline([])
        gate.open()
        otherContinuation.finish()
        authContinuation.finish()

        let session = makeSessionResponse(id: "s9", attention: "turn_finished")
        await waitUntil(timeout: .milliseconds(200)) { self.seenStore(agent: "agent-2").hasSurfaced(session) }
        XCTAssertFalse(
            seenStore(agent: "agent-2").hasSurfaced(session),
            "the next account must not inherit this one's record"
        )
    }

    func testConnectToThatComputerWhileThePostWaitsRecordsNothing() async {
        // Its own event stream now covers that attention, with the request
        // title; recording the user-event copy would mute that stream's alert.
        seenStore(agent: "agent-2").adoptBaseline([])
        let presenter = FakeAttentionPresenter()
        let gate = AsyncGate()
        presenter.setOtherPostGate(gate)
        let environment = Environment()
        let (others, otherContinuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(
            presenter: presenter, others: others, authStates: authStates, environment: environment
        )
        coordinator.start()
        authContinuation.yield(.userOnly)

        otherContinuation.yield(.raised(makeOtherAttention(agentId: "agent-2", sessionId: "s9")))
        await waitUntil { presenter.postedOther.count == 1 }
        environment.agentId = "agent-2"
        authContinuation.yield(.fullyConnected)
        await waitUntil { presenter.authRequestCount == 1 }
        gate.open()
        otherContinuation.finish()
        authContinuation.finish()

        let session = makeSessionResponse(id: "s9", attention: "turn_finished")
        await waitUntil(timeout: .milliseconds(200)) { self.seenStore(agent: "agent-2").hasSurfaced(session) }
        XCTAssertFalse(seenStore(agent: "agent-2").hasSurfaced(session))
    }

    func testIncompatibleServerWhileUserOnlyDropsEveryAlert() async {
        // Other computers' alerts can show from .userOnly.
        let presenter = FakeAttentionPresenter()
        let (authStates, continuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, authStates: authStates)
        coordinator.start()
        continuation.yield(.userOnly)
        continuation.yield(.incompatibleServer(AuthState.IncompatibleServer(reason: "x", minClientVersion: 1, storeUrl: "", storeFallbackUrl: "")))
        continuation.finish()
        await waitUntil { presenter.removeAllCount == 1 }
        XCTAssertEqual(presenter.removeAllCount, 1)
    }

    func testAfterAnAgentSwitchThePreviousAgentsAttentionPosts() async {
        // Once disconnected, nothing else alerts for that computer.
        let presenter = FakeAttentionPresenter()
        let (others, otherContinuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others, authStates: authStates)
        coordinator.start()
        authContinuation.yield(.fullyConnected)
        authContinuation.yield(.userOnly)
        await waitUntil { presenter.removedAgents.count == 1 }

        otherContinuation.yield(.raised(makeOtherAttention(agentId: "agent-1", sessionId: "s1")))
        await waitUntil { presenter.postedOther.count == 1 }
        XCTAssertEqual(presenter.postedOther.map(\.agent_id), ["agent-1"])
        otherContinuation.finish()
        authContinuation.finish()
    }

    func testOtherAttentionAfterSignOutIsNotPosted() async {
        let presenter = FakeAttentionPresenter()
        let (others, otherContinuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others, authStates: authStates)
        coordinator.start()
        authContinuation.yield(.unauthenticated)
        await waitUntil { presenter.removeAllCount == 1 }

        otherContinuation.yield(.raised(makeOtherAttention()))
        otherContinuation.finish()
        await waitUntil(timeout: .milliseconds(200)) { !presenter.postedOther.isEmpty }
        XCTAssertTrue(presenter.postedOther.isEmpty, "the next account must not see this one's alerts")
        authContinuation.finish()
    }

    func testDuplicateWithinTheWindowDoesNotRingAgain() async {
        // Two relay tunnels of one agent for a moment deliver one attention twice.
        let presenter = FakeAttentionPresenter()
        let environment = Environment()
        let (others, continuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others, environment: environment)
        coordinator.start()
        let first = makeOtherAttention(reason: "awaiting_permission", requestId: "r1")

        continuation.yield(.raised(first))
        await waitUntil { presenter.postedOther.count == 1 }
        environment.now += AttentionCoordinator.recentWindow - 1
        continuation.yield(.raised(first))
        // A new request of the same session is a new attention.
        continuation.yield(.raised(makeOtherAttention(reason: "awaiting_permission", requestId: "r2")))
        await waitUntil { presenter.postedOther.count == 2 }
        XCTAssertEqual(presenter.postedOther.map(\.request_id), ["r1", "r2"])

        environment.now += AttentionCoordinator.recentWindow
        continuation.yield(.raised(first))
        await waitUntil { presenter.postedOther.count == 3 }
        XCTAssertEqual(presenter.postedOther.map(\.request_id), ["r1", "r2", "r1"], "the window is not a lasting memory")
        continuation.finish()
    }

    func testIdenticalStillDeliveredAlertRingsAgainAfterTheWindow() async {
        // A clear of another computer's alert can be lost, so a delivered-set
        // check would mute every later turn of that session for good.
        let presenter = FakeAttentionPresenter()
        presenter.setDeliveredAlerts([
            DeliveredAlert(sessionId: "s9", agentId: "agent-2", reason: "turn_finished", exitReason: nil, requestId: nil),
        ])
        let environment = Environment()
        let (others, continuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others, environment: environment)
        coordinator.start()

        continuation.yield(.raised(makeOtherAttention(sessionId: "s9", reason: "turn_finished")))
        await waitUntil { presenter.postedOther.count == 1 }
        environment.now += AttentionCoordinator.recentWindow
        continuation.yield(.raised(makeOtherAttention(sessionId: "s9", reason: "turn_finished")))
        continuation.finish()
        await waitUntil { presenter.postedOther.count == 2 }
        XCTAssertEqual(presenter.postedOther.map(\.reason), ["turn_finished", "turn_finished"])
    }

    func testSignOutForgetsRecentOtherAlerts() async {
        // The next account's identical attention must ring.
        let presenter = FakeAttentionPresenter()
        let (others, otherContinuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others, authStates: authStates)
        coordinator.start()
        otherContinuation.yield(.raised(makeOtherAttention()))
        await waitUntil { presenter.postedOther.count == 1 }

        authContinuation.yield(.unauthenticated)
        authContinuation.yield(.fullyConnected)
        await waitUntil { presenter.authRequestCount == 1 }
        otherContinuation.yield(.raised(makeOtherAttention()))
        await waitUntil { presenter.postedOther.count == 2 }
        XCTAssertEqual(presenter.postedOther.count, 2)
        otherContinuation.finish()
        authContinuation.finish()
    }

    func testOtherComputersClearRemovesItsAlertAndItsNextAttentionRingsAtOnce() async {
        // Answered on that computer: its alert goes, and the next attention of
        // the session is new even within the duplicate window.
        seenStore(agent: "agent-2").adoptBaseline([])
        let presenter = FakeAttentionPresenter()
        let (others, continuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others, authStates: authStates)
        coordinator.start()
        authContinuation.yield(.fullyConnected)
        await waitUntil { presenter.authRequestCount == 1 }
        continuation.yield(.raised(makeOtherAttention(agentId: "agent-2", sessionId: "s9")))
        // Session ids are unique only on one computer.
        continuation.yield(.raised(makeOtherAttention(agentId: "agent-3", sessionId: "s9")))
        await waitUntil { presenter.postedOther.count == 2 }
        let posted = makeSessionResponse(id: "s9", attention: "turn_finished")
        XCTAssertTrue(seenStore(agent: "agent-2").hasSurfaced(posted))

        continuation.yield(.cleared(agentId: "agent-2", sessionId: "s9"))
        await waitUntil { presenter.removedOther.count == 1 }
        XCTAssertEqual(presenter.removedOther, [OtherAlert(agentId: "agent-2", sessionId: "s9")])
        XCTAssertFalse(
            seenStore(agent: "agent-2").hasSurfaced(posted),
            "switching to that computer may post its next attention"
        )

        continuation.yield(.raised(makeOtherAttention(agentId: "agent-3", sessionId: "s9")))
        continuation.yield(.raised(makeOtherAttention(agentId: "agent-2", sessionId: "s9")))
        await waitUntil { presenter.postedOther.count == 3 }
        await waitUntil(timeout: .milliseconds(200)) { presenter.postedOther.count > 3 }
        XCTAssertEqual(
            presenter.postedOther.map(\.agent_id),
            ["agent-2", "agent-3", "agent-2"],
            "the other computer's duplicate stays muted"
        )
        continuation.finish()
        authContinuation.finish()
    }

    func testTheConnectedAgentsClearIsLeftToItsOwnSocket() async {
        // Arriving after its socket posted the next alert, it would remove it.
        let presenter = FakeAttentionPresenter()
        let (others, continuation) = AsyncStream.makeStream(of: AttentionUserEvent.self)
        let (authStates, authContinuation) = AsyncStream.makeStream(of: AuthState.self)
        let coordinator = makeCoordinator(presenter: presenter, others: others, authStates: authStates)
        coordinator.start()
        authContinuation.yield(.fullyConnected)
        await waitUntil { presenter.authRequestCount == 1 }

        continuation.yield(.cleared(agentId: "agent-1", sessionId: "own"))
        continuation.yield(.cleared(agentId: "agent-2", sessionId: "s9"))
        await waitUntil { presenter.removedOther.count == 1 }

        XCTAssertEqual(presenter.removedOther, [OtherAlert(agentId: "agent-2", sessionId: "s9")])
        continuation.finish()
        authContinuation.finish()
    }

    func testReconcileLeavesOtherComputersAlerts() async {
        // Another computer's session is never in this agent's snapshot; its
        // alert must not read as "attention gone".
        markBaselineTaken()
        let presenter = FakeAttentionPresenter()
        presenter.setDeliveredAlerts([
            DeliveredAlert(sessionId: "other", agentId: "agent-2", reason: "turn_finished", exitReason: nil, requestId: nil),
            DeliveredAlert(sessionId: "own", agentId: "agent-1", reason: "turn_finished", exitReason: nil, requestId: nil),
            DeliveredAlert(sessionId: "legacy", agentId: nil, reason: nil, exitReason: nil, requestId: nil),
        ])
        let coordinator = makeCoordinator(
            presenter: presenter,
            snapshot: { [makeSessionResponse(id: "a", attention: "awaiting_permission")] }
        )
        await coordinator.reconcile()
        XCTAssertEqual(presenter.removed.sorted(), ["legacy", "own"])
        XCTAssertEqual(presenter.postedIds, ["a"])
        XCTAssertEqual(presenter.postedAgentIds, ["agent-1"], "a local alert names its agent")
    }
}
