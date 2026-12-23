import XCTest
@testable import Mobaide

/// The terminal drawer's state. Its own rules: `synced` (the list reads as
/// agent-authoritative only while the bus is up *and* a snapshot has landed,
/// so a dropped tunnel shows "Reconnecting…" instead of a stale list), the
/// agent → workspace → session tree, and which other agents it holds open.
@MainActor
final class SessionsPanelModelTests: XCTestCase {
    private struct Stack {
        let model: SessionsPanelModel
        let sessionRepository: SessionRepository
        let agentRepository: AgentRepository
        let workspacesRepository: WorkspacesRepository
        let channels: OtherAgentChannels
        let bus: AgentEventBus
        let factory: FakeWebSocketTransportFactory
        let workspaceOrderSaves: WorkspaceOrderSaves
    }

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeStack(connectedAgentId: String? = "a1") -> Stack {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let factory = FakeWebSocketTransportFactory()
        let bus = AgentEventBus(
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore
        )
        let agentAPI = AgentAPI(
            baseURL: { "https://agent.test" },
            tokens: FakeAgentTokens(token: AgentToken(value: "tok")),
            client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        )
        let sessionRepository = SessionRepository(
            agentAPI: agentAPI,
            agentEventBus: bus,
            terminalSessionStore: TerminalTestSupport.store(harness),
            sessionManager: harness.sessionManager
        )
        let centralAPI = TerminalTestSupport.stubbedCentralAPI()
        let agentRepository = AgentRepository(centralAPI: centralAPI, userIdentityStore: harness.userIdentityStore)
        let workspacesRepository = WorkspacesRepository(
            agentAPI: agentAPI,
            agentEventBus: bus,
            sessionManager: harness.sessionManager
        )
        // Never started: holds are counted, but no socket opens.
        let channels = OtherAgentChannels(
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
            authStates: { AsyncStream { $0.finish() } },
            isAuthenticated: { true },
            relayServerURL: { "https://relay.example.com" },
            mintToken: { _ in "minted" },
            secure: HTTPBackedAgentChannel(client: HTTPClient())
        )
        let workspaceOrderSaves = WorkspaceOrderSaves(
            workspacesRepository: workspacesRepository,
            otherAgentChannels: channels,
            connectedAgentId: { connectedAgentId }
        )
        let model = SessionsPanelModel(
            sessionRepository: sessionRepository,
            agentEventBus: bus,
            workspacesRepository: workspacesRepository,
            customAgentTypesRepository: CustomAgentTypesRepository(
                centralAPI: centralAPI,
                userIdentityStore: harness.userIdentityStore
            ),
            agentRepository: agentRepository,
            otherAgentChannels: channels,
            folds: SessionsPanelFolds(preferences: TerminalTestSupport.isolatedPreferencesStore()),
            connectedAgentId: connectedAgentId,
            workspaceOrderSaves: workspaceOrderSaves
        )
        return Stack(
            model: model,
            sessionRepository: sessionRepository,
            agentRepository: agentRepository,
            workspacesRepository: workspacesRepository,
            channels: channels,
            bus: bus,
            factory: factory,
            workspaceOrderSaves: workspaceOrderSaves
        )
    }

    /// Starts the repositories and the bus, then pushes the workspaces and
    /// the sessions the connected agent has.
    private func pushLiveLists(_ stack: Stack, workspaces: String, sessions: String) async throws {
        stack.sessionRepository.start()
        stack.workspacesRepository.start()
        await stack.bus.start()
        let connection = try await stack.factory.connection(1)
        connection.emit(.opened)
        connection.emit(.text(#"{"type":"projects.changed","payload":{"projects":[\#(workspaces)]}}"#))
        connection.emit(.text(#"{"type":"sessions.changed","payload":{"sessions":[\#(sessions)]}}"#))
        await waitUntil { stack.sessionRepository.sessionsSynced && !stack.workspacesRepository.currentWorkspaces.isEmpty }
    }

    private func sessionJSON(_ id: String, workspace: String? = nil, cwd: String? = nil) -> String {
        var fields = [#""session_id":"\#(id)""#, #""state":"running""#, #""created_at":"t""#]
        if let workspace { fields.append(#""project_name":"\#(workspace)""#) }
        if let cwd { fields.append(#""cwd":"\#(cwd)""#) }
        return "{\(fields.joined(separator: ","))}"
    }

    private func workspaceJSON(_ name: String, path: String) -> String {
        #"{"name":"\#(name)","path":"\#(path)","is_git":true}"#
    }

    private func snapshot(_ id: String, _ state: String) -> String {
        #"{"type":"sessions.changed","payload":{"sessions":[{"session_id":"\#(id)","state":"\#(state)","created_at":"t"}]}}"#
    }

    private func agentsJSON(_ agents: [(id: String, online: Bool)] = [("a1", true), ("a2", false)]) -> String {
        let items = agents.map {
            #"{"agent_id":"\#($0.id)","name":"\#($0.id)-name","online":\#($0.online),"created_at":"t"}"#
        }
        return "[\(items.joined(separator: ","))]"
    }

    func testSyncedNeedsBothALiveBusAndASnapshot() async throws {
        let stack = makeStack()
        let observeSynced = Task { await stack.model.observeSessionsSynced() }
        let observeConnection = Task { await stack.model.observeConnection() }
        let observeSessions = Task { await stack.model.observeSessions() }
        defer {
            observeSynced.cancel()
            observeConnection.cancel()
            observeSessions.cancel()
        }
        XCTAssertFalse(stack.model.synced)

        stack.sessionRepository.start()
        await stack.bus.start()
        let connection = try await stack.factory.connection(1)
        connection.emit(.opened)
        // The socket is up but nothing authoritative has arrived yet.
        await waitUntil(timeout: .milliseconds(200)) { false }
        XCTAssertFalse(stack.model.synced, "an open socket alone proves nothing about the list")

        connection.emit(.text(snapshot("s1", "running")))
        await waitUntil { stack.model.synced }
        XCTAssertTrue(stack.model.synced)
        XCTAssertEqual(stack.model.sessions.map(\.session_id), ["s1"])

        connection.emit(.closed(code: 1006, reason: ""))
        await waitUntil { !stack.model.synced }
        XCTAssertFalse(stack.model.synced, "the cached list outlives the tunnel, its authority does not")
        XCTAssertEqual(stack.model.sessions.map(\.session_id), ["s1"], "the rows stay for when the bus returns")
    }

    /// Another agent's channel costs a socket and a minted token: only the
    /// online ones are held, only while the drawer shows, and the set follows
    /// the account's list. Online comes from that list, never from a socket.
    func testTheOpenDrawerHoldsTheOtherOnlineAgentsOnly() async {
        let stack = makeStack(connectedAgentId: "a1")
        let observe = Task { await stack.model.observeAgents() }
        defer { observe.cancel() }
        let holders = { ["a1", "a2", "a3"].map { stack.channels.holderCount($0) } }
        StubURLProtocol.enqueue(status: 200, body: agentsJSON([("a1", true), ("a2", true), ("a3", false)]))
        await stack.model.refreshAgents()
        await waitUntil { stack.model.agents.count == 3 }
        XCTAssertEqual(holders(), [0, 0, 0], "a closed drawer holds nothing")

        stack.model.setOpen(true)
        XCTAssertEqual(holders(), [0, 1, 0])

        StubURLProtocol.enqueue(status: 200, body: agentsJSON([("a1", true), ("a2", false), ("a3", true)]))
        await stack.model.refreshAgents()
        await waitUntil { holders() == [0, 0, 1] }
        XCTAssertEqual(holders(), [0, 0, 1])

        stack.model.setOpen(false)
        XCTAssertEqual(holders(), [0, 0, 0])
    }

    func testTheTreeGroupsTheConnectedAgentsSessionsUnderItsWorkspaces() async throws {
        let stack = makeStack(connectedAgentId: "a1")
        let observers = [
            Task { await stack.model.observeAgents() },
            Task { await stack.model.observeSessions() },
            Task { await stack.model.observeSessionsSynced() },
            Task { await stack.model.observeConnection() },
            Task { await stack.model.observeWorkspaces() },
        ]
        defer { observers.forEach { $0.cancel() } }
        StubURLProtocol.enqueue(status: 200, body: agentsJSON([("a1", true), ("a2", true), ("a3", false)]))
        await stack.model.refreshAgents()
        try await pushLiveLists(
            stack,
            workspaces: [workspaceJSON("api", path: "/srv/api"), workspaceJSON("web", path: "/srv/web")]
                .joined(separator: ","),
            sessions: [sessionJSON("s1", workspace: "web"), sessionJSON("s2", cwd: "/srv/api/src")]
                .joined(separator: ",")
        )
        await waitUntil { stack.model.synced && stack.model.workspaces.count == 2 && stack.model.agents.count == 3 }

        // The other online agent waits on its own channel; the offline one is
        // a header only.
        XCTAssertEqual(stack.model.rows(departingSessionId: nil).map(\.id), [
            "agent:a1",
            "group:a1/w:api", "session:a1/s2",
            "group:a1/w:web", "session:a1/s1",
            "agent:a2", "note:a2",
            "agent:a3",
        ])

        stack.model.toggleFold("a1/w:web")
        stack.model.toggleFold("a2")
        XCTAssertEqual(stack.model.rows(departingSessionId: nil).map(\.id), [
            "agent:a1",
            "group:a1/w:api", "session:a1/s2",
            "group:a1/w:web",
            "agent:a2",
            "agent:a3",
        ])
    }

    func testAFailedAgentsRefreshKeepsTheCachedList() async throws {
        let stack = makeStack(connectedAgentId: "a1")
        StubURLProtocol.enqueue(status: 200, body: agentsJSON())
        try await stack.agentRepository.refreshAgents()
        StubURLProtocol.enqueue(status: 500, body: "")

        // Best effort: the drawer must still render whatever the agents screen
        // already fetched.
        await stack.model.refreshAgents()

        XCTAssertEqual(stack.agentRepository.currentAgents.map(\.agent_id), ["a1", "a2"])
    }

    func testInitSeedsSyncedFromALiveBusAndSnapshot() async throws {
        let stack = makeStack()
        let observeSessions = Task { await stack.model.observeSessions() }
        let observeSynced = Task { await stack.model.observeSessionsSynced() }
        let observeConnection = Task { await stack.model.observeConnection() }
        defer {
            observeSessions.cancel()
            observeSynced.cancel()
            observeConnection.cancel()
        }
        stack.sessionRepository.start()
        await stack.bus.start()
        let connection = try await stack.factory.connection(1)
        connection.emit(.opened)
        connection.emit(.text(snapshot("s1", "running")))
        await waitUntil { stack.model.synced }

        let late = SessionsPanelModel(
            sessionRepository: stack.sessionRepository,
            agentEventBus: stack.bus,
            workspacesRepository: stack.workspacesRepository,
            customAgentTypesRepository: CustomAgentTypesRepository(
                centralAPI: TerminalTestSupport.stubbedCentralAPI(),
                userIdentityStore: SessionHarness().userIdentityStore
            ),
            agentRepository: stack.agentRepository,
            otherAgentChannels: stack.channels,
            folds: SessionsPanelFolds(preferences: TerminalTestSupport.isolatedPreferencesStore()),
            connectedAgentId: "a1",
            workspaceOrderSaves: stack.workspaceOrderSaves
        )

        // A terminal that opens with the drawer up (a stop hand-off) must show
        // the list on its first frame, not "Reconnecting…".
        XCTAssertTrue(late.synced)
        XCTAssertEqual(late.sessions.map(\.session_id), ["s1"])
    }

    func testStopSendsTheDeleteAndReportsSuccess() async throws {
        let stack = makeStack()
        StubURLProtocol.enqueue(status: 204, body: "")

        let stopped = try await stack.model.stopSession("s1", force: true)

        XCTAssertEqual(stopped, SessionsPanelModel.StoppedSession(nextSessionId: nil))
        XCTAssertNil(stack.model.stopping)
        let request = try XCTUnwrap(StubURLProtocol.requests.first)
        XCTAssertEqual(request.httpMethod, "DELETE")
        XCTAssertEqual(request.url?.absoluteString, "https://agent.test/api/sessions/s1?force=true")
    }

    /// Another client, or a push, got there first: the session the user asked
    /// to stop is gone, which is the outcome they wanted.
    func testStopTreatsA404AsAlreadyStopped() async throws {
        let stack = makeStack()
        StubURLProtocol.enqueue(status: 404, body: #"{"detail":"Session not found"}"#)

        let stopped = try await stack.model.stopSession("s1", force: false)

        XCTAssertEqual(stopped, SessionsPanelModel.StoppedSession(nextSessionId: nil))
        XCTAssertNil(stack.model.stopping)
    }

    func testStopRethrowsOtherFailuresAndReenablesTheControls() async {
        let stack = makeStack()
        StubURLProtocol.enqueue(status: 503, body: "agent offline")

        do {
            _ = try await stack.model.stopSession("s1", force: false)
            XCTFail("a 503 must surface as a failure")
        } catch let error as APIError {
            XCTAssertEqual(error.code, 503)
        } catch {
            XCTFail("unexpected error \(error)")
        }
        XCTAssertNil(stack.model.stopping)
    }

    /// "Nearest" is in the order the panel shows (api's s2, then web's s1 and
    /// s3): the agent's own list order would hand over to s3.
    func testStopNamesTheNearestOpenSessionInTheTreeOrder() async throws {
        let stack = makeStack()
        try await pushLiveLists(
            stack,
            workspaces: [workspaceJSON("api", path: "/srv/api"), workspaceJSON("web", path: "/srv/web")]
                .joined(separator: ","),
            sessions: [
                sessionJSON("s1", workspace: "web"),
                sessionJSON("s2", workspace: "api"),
                sessionJSON("s3", workspace: "web"),
            ].joined(separator: ",")
        )
        StubURLProtocol.enqueue(status: 204, body: "")

        let stopped = try await stack.model.stopSession("s2", force: false)

        XCTAssertEqual(stopped, SessionsPanelModel.StoppedSession(nextSessionId: "s1"))
    }

    private func row(_ id: String, _ state: String = "running") -> SessionResponse {
        makeSessionResponse(id: id, state: state)
    }

    private func nearest(_ snapshot: [SessionResponse], _ current: [SessionResponse], _ stoppedId: String) -> String? {
        SessionsPanelModel.nearestOpenSessionId(snapshot: snapshot, current: current, stoppedId: stoppedId)
    }

    func testNearestPrefersTheRowBelowThenTheRowAbove() {
        let list = [row("a"), row("b"), row("c")]

        XCTAssertEqual(nearest(list, list, "b"), "c")
        XCTAssertEqual(nearest(list, list, "c"), "b")
        XCTAssertEqual(nearest(list, list, "a"), "b")
    }

    func testNearestWidensOutwardPastRowsThatAreNotOpen() {
        let list = [row("a"), row("b", "stopped"), row("c"), row("d", "crashed"), row("e")]

        // One away on both sides is closed; two below beats two above.
        XCTAssertEqual(nearest(list, list, "c"), "e")
        XCTAssertEqual(nearest(list, [row("a"), row("c"), row("d", "crashed")], "c"), "a")
    }

    /// The agent's push can drop the stopped row before the stop resolves.
    func testNearestKeepsTheSnapshotPositionsAfterTheStoppedRowLeft() {
        let snapshot = [row("a"), row("b"), row("c"), row("d")]

        XCTAssertEqual(nearest(snapshot, [row("a"), row("c"), row("d")], "b"), "c")
    }

    func testNearestSkipsANeighbourThatHasSinceGoneOrStopped() {
        let snapshot = [row("a"), row("b"), row("c"), row("d")]

        XCTAssertEqual(nearest(snapshot, [row("a"), row("b"), row("d")], "b"), "a")
        XCTAssertEqual(nearest(snapshot, [row("a", "stopped"), row("c", "stopping"), row("d")], "b"), "d")
    }

    func testNearestIgnoresSessionsThatOnlyAppearedAfterTheSnapshot() {
        let snapshot = [row("a", "stopped"), row("b")]

        XCTAssertNil(nearest(snapshot, [row("a", "stopped"), row("z")], "b"))
    }

    // MARK: - Order and "Other workspaces"

    private func observeAll(_ stack: Stack) -> [Task<Void, Never>] {
        [
            Task { await stack.model.observeAgents() },
            Task { await stack.model.observeSessions() },
            Task { await stack.model.observeSessionsSynced() },
            Task { await stack.model.observeConnection() },
            Task { await stack.model.observeWorkspaces() },
        ]
    }

    func testTheTreeListsOnlineAgentsFirstAndFoldsTheEmptyWorkspacesAway() async throws {
        let stack = makeStack(connectedAgentId: "a1")
        let observers = observeAll(stack)
        defer { observers.forEach { $0.cancel() } }
        StubURLProtocol.enqueue(status: 200, body: agentsJSON([("a3", false), ("a1", true), ("a2", true)]))
        await stack.model.refreshAgents()
        try await pushLiveLists(
            stack,
            workspaces: [
                workspaceJSON("api", path: "/srv/api"),
                workspaceJSON("web", path: "/srv/web"),
                workspaceJSON("docs", path: "/srv/docs"),
            ].joined(separator: ","),
            sessions: sessionJSON("s1", workspace: "web")
        )
        await waitUntil { stack.model.synced && stack.model.workspaces.count == 3 && stack.model.agents.count == 3 }

        XCTAssertEqual(stack.model.rows(departingSessionId: nil).map(\.id), [
            "agent:a1",
            "group:a1/w:web", "session:a1/s1",
            "idle:a1",
            "agent:a2", "note:a2",
            "agent:a3",
        ])

        // The one fold that starts closed: toggled means open.
        stack.model.toggleFold("a1/idle")
        XCTAssertEqual(stack.model.rows(departingSessionId: nil).map(\.id), [
            "agent:a1",
            "group:a1/w:web", "session:a1/s1",
            "idle:a1", "idle:a1/api", "idle:a1/docs",
            "agent:a2", "note:a2",
            "agent:a3",
        ])
    }

    func testReorderSavesTheAccountsWholeOrderOnlineThenOffline() async throws {
        let stack = makeStack(connectedAgentId: "a1")
        let observe = Task { await stack.model.observeAgents() }
        defer { observe.cancel() }
        StubURLProtocol.enqueue(status: 200, body: agentsJSON([("o1", false), ("a1", true), ("o2", false), ("a2", true)]))
        await stack.model.refreshAgents()
        await waitUntil { stack.model.agents.count == 4 }
        XCTAssertEqual(stack.model.reorderSections.map(\.id), [
            SessionsPanelModel.onlineAgentsSection, SessionsPanelModel.offlineAgentsSection,
        ])
        StubURLProtocol.enqueue(status: 200, body: agentsJSON([("a2", true), ("a1", true), ("o1", false), ("o2", false)]))

        stack.model.reorder(sectionId: SessionsPanelModel.onlineAgentsSection, ids: ["a2", "a1"])
        await waitUntil { StubURLProtocol.requests.contains { $0.httpMethod == "PUT" } }

        let put = try XCTUnwrap(zip(StubURLProtocol.requests, StubURLProtocol.bodies).first { $0.0.httpMethod == "PUT" })
        XCTAssertEqual(put.0.url?.path, "/api/agents/order")
        XCTAssertEqual(try JSONDecoder().decode(AgentOrderRequest.self, from: put.1).agent_ids, ["a2", "a1", "o1", "o2"])
    }

    func testWorkspaceReorderSendsTheWholeListWithTheIdleWorkspacesInTheirPlaces() async throws {
        let stack = makeStack(connectedAgentId: "a1")
        let observers = observeAll(stack)
        defer { observers.forEach { $0.cancel() } }
        StubURLProtocol.enqueue(status: 200, body: agentsJSON([("a1", true)]))
        await stack.model.refreshAgents()
        // b, c and d hold sessions; a and e sit under "Other workspaces".
        try await pushLiveLists(
            stack,
            workspaces: ["a", "b", "c", "d", "e"].map { workspaceJSON($0, path: "/w/\($0)") }.joined(separator: ","),
            sessions: [
                sessionJSON("s1", workspace: "b"), sessionJSON("s2", workspace: "c"), sessionJSON("s3", workspace: "d"),
            ].joined(separator: ",")
        )
        await waitUntil { stack.model.synced && stack.model.workspaces.count == 5 && stack.model.agents.count == 1 }
        let sectionId = SessionsPanelModel.workspacesSectionId(agentId: "a1")
        XCTAssertEqual(stack.model.reorderSections.first { $0.id == sectionId }?.entries.map(\.id), ["b", "c", "d"])
        StubURLProtocol.hold = { $0.httpMethod == "PATCH" }
        StubURLProtocol.enqueue(
            status: 200,
            body: "[" + ["a", "d", "b", "c", "e"].map { workspaceJSON($0, path: "/w/\($0)") }.joined(separator: ",") + "]"
        )

        stack.model.reorder(sectionId: sectionId, ids: ["d", "b", "c"])
        await waitUntil { StubURLProtocol.requests.contains { $0.httpMethod == "PATCH" } }

        let patch = try XCTUnwrap(zip(StubURLProtocol.requests, StubURLProtocol.bodies).first { $0.0.httpMethod == "PATCH" })
        XCTAssertEqual(patch.0.url?.path, "/api/projects/order")
        XCTAssertEqual(try JSONDecoder().decode(WorkspaceOrderRequest.self, from: patch.1).names, ["a", "d", "b", "c", "e"])
        // Shown at once, while the agent has not answered.
        XCTAssertEqual(
            stack.model.rows(departingSessionId: nil).compactMap { row -> String? in
                if case .group(let header) = row { return header.key }
                return nil
            },
            ["w:d", "w:b", "w:c"]
        )
        StubURLProtocol.releaseHeld()
        await waitUntil { stack.workspaceOrderSaves.overrides.isEmpty }
        XCTAssertNil(stack.model.reorderError)
    }
}
