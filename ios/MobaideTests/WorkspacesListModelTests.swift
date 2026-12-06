import XCTest
@testable import Mobaide

@MainActor
final class WorkspacesListModelTests: XCTestCase {
    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeStack(
        sleeper: any Sleeper,
        agentRepository: AgentRepository? = nil
    ) -> (WorkspacesListModel, WorkspacesRepository, AgentEventBus, FakeWebSocketTransportFactory) {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let factory = FakeWebSocketTransportFactory()
        let bus = AgentEventBus(
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore
        )
        let client = HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        let agentAPI = AgentAPI(
            baseURL: { "http://agent.example.com" },
            tokens: FakeAgentTokens(token: AgentToken(value: "tok")),
            client: client
        )
        let repo = WorkspacesRepository(agentAPI: agentAPI, agentEventBus: bus, sessionManager: harness.sessionManager)
        repo.start()
        let model = WorkspacesListModel(
            repository: repo,
            agentEventBus: bus,
            agentRepository: agentRepository ?? AgentRepository(
                centralAPI: TerminalTestSupport.stubbedCentralAPI(),
                userIdentityStore: harness.userIdentityStore
            ),
            connectedAgentId: "a1",
            sleeper: sleeper
        )
        return (model, repo, bus, factory)
    }

    private func startObserving(_ model: WorkspacesListModel) {
        Task { await model.observeWorkspaces() }
    }

    private func feedConnected(
        _ bus: AgentEventBus,
        _ factory: FakeWebSocketTransportFactory
    ) async throws -> FakeWebSocketConnection {
        await bus.start()
        let connection = try await factory.connection(1)
        connection.emit(.opened)
        return connection
    }

    private func workspacesChanged(_ items: [(String, Int)]) -> String {
        let payload = items
            .map { #"{"name":"\#($0.0)","path":"/\#($0.0)","order":\#($0.1)}"# }
            .joined(separator: ",")
        return #"{"type":"projects.changed","payload":{"projects":[\#(payload)]}}"#
    }

    private func workspaceListBody(_ items: [(String, Int)]) -> String {
        "[" + items.map { #"{"name":"\#($0.0)","path":"/\#($0.0)","order":\#($0.1)}"# }.joined(separator: ",") + "]"
    }

    private func waitUntil(_ predicate: @escaping () -> Bool) async {
        let deadline = ContinuousClock.now.advanced(by: .seconds(2))
        while ContinuousClock.now < deadline {
            if predicate() { return }
            try? await Task.sleep(for: .milliseconds(2))
        }
    }

    func testReorderIsOptimisticThenReconcilesFromEvent() async throws {
        let (model, _, bus, factory) = makeStack(sleeper: RecordingSleeper())
        startObserving(model)
        let connection = try await feedConnected(bus, factory)
        connection.emit(.text(workspacesChanged([("a", 0), ("b", 1), ("c", 2)])))
        await waitUntil { model.workspaces.map(\.name) == ["a", "b", "c"] }

        StubURLProtocol.enqueue(status: 200, body: workspaceListBody([("c", 0), ("a", 1), ("b", 2)]))
        model.move(from: IndexSet(integer: 2), to: 0)
        XCTAssertEqual(model.workspaces.map(\.name), ["c", "a", "b"], "optimistic order applied immediately")

        connection.emit(.text(workspacesChanged([("c", 0), ("a", 1), ("b", 2)])))
        await waitUntil { model.workspaces.map(\.name) == ["c", "a", "b"] }

        // A later snapshot in a different order proves the pending override was
        // cleared (otherwise it would keep forcing c-a-b).
        connection.emit(.text(workspacesChanged([("a", 0), ("b", 1), ("c", 2)])))
        await waitUntil { model.workspaces.map(\.name) == ["a", "b", "c"] }
        XCTAssertEqual(model.workspaces.map(\.name), ["a", "b", "c"], "pending order cleared after reconcile")
    }

    func testReorderFailureRevertsAndMessages() async throws {
        let (model, _, bus, factory) = makeStack(sleeper: RecordingSleeper())
        startObserving(model)
        let connection = try await feedConnected(bus, factory)
        connection.emit(.text(workspacesChanged([("a", 0), ("b", 1), ("c", 2)])))
        await waitUntil { model.workspaces.map(\.name) == ["a", "b", "c"] }

        StubURLProtocol.enqueue(status: 500, body: "boom")
        model.move(from: IndexSet(integer: 0), to: 3)
        XCTAssertEqual(model.workspaces.map(\.name), ["b", "c", "a"], "optimistic order applied immediately")

        await waitUntil { model.message != nil }
        XCTAssertEqual(model.workspaces.map(\.name), ["a", "b", "c"], "reverts to authoritative order on failure")
        XCTAssertEqual(model.message, "Reorder failed — reverted.")
    }

    func testWorkspaceUndoRecreatesAndRemindsAboutLinearKey() async {
        StubURLProtocol.enqueue(status: 200, body: "")
        StubURLProtocol.enqueue(status: 200, body: #"{"name":"x","path":"/x","has_linear_key":false}"#)
        let (model, _, _, _) = makeStack(sleeper: ManualSleeper())
        let target = WorkspaceInfo(name: "x", path: "/x", has_linear_key: true)

        model.delete(target)
        await waitUntil { model.undoToast != nil }
        XCTAssertNotNil(model.undoToast, "delete shows an undo snackbar")

        model.undo()
        await waitUntil { model.message != nil }
        XCTAssertEqual(model.message, "Restored — re-enter the Linear API key in Edit.")

        let methods = StubURLProtocol.requests.map { $0.httpMethod }
        XCTAssertEqual(methods, ["DELETE", "POST"], "undo re-creates via POST after the immediate DELETE")
    }

    func testBusyWorkspaceDeleteSurfacesServerConflict() async {
        StubURLProtocol.enqueue(status: 409, body: #"{"detail":"Workspace 'x' has an active auto-scan."}"#)
        let (model, _, _, _) = makeStack(sleeper: ManualSleeper())

        model.delete(WorkspaceInfo(name: "x", path: "/x"))
        await waitUntil { model.message != nil }
        XCTAssertEqual(model.message, "Workspace 'x' has an active auto-scan.")
        XCTAssertNil(model.undoToast, "a refused delete shows no undo snackbar")
    }

    func testOfflineFollowsTheListedFlagNotTheStreamAndTheSnapshotFillsTheListOnReturn() async throws {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let agentRepository = AgentRepository(
            centralAPI: TerminalTestSupport.stubbedCentralAPI(),
            userIdentityStore: harness.userIdentityStore
        )
        StubURLProtocol.enqueue(status: 200, body: #"[{"agent_id":"a1","name":"desktop","online":false,"created_at":"t"}]"#)
        try await agentRepository.refreshAgents()
        let (model, _, bus, factory) = makeStack(sleeper: RecordingSleeper(), agentRepository: agentRepository)
        startObserving(model)
        let observeAgents = Task { await model.observeAgents() }
        let observeConnection = Task { await model.observeConnection() }
        defer {
            observeAgents.cancel()
            observeConnection.cancel()
        }

        XCTAssertTrue(model.isOffline, "the init seeds offline from the cached agent list")
        XCTAssertTrue(model.workspaces.isEmpty)

        // The relay accepts the stream of an offline computer, then closes it with 4012.
        let connection = try await feedConnected(bus, factory)
        await waitUntil { !model.isReconnecting }
        XCTAssertTrue(model.isOffline, "a short open stream does not prove the computer is up")

        // agent.status_changed patches the list.
        await agentRepository.updateAgentOnline(agentId: "a1", online: true, protocolVersion: nil)
        await waitUntil { !model.isOffline }
        XCTAssertFalse(model.isOffline, "the computer listed online is no longer offline")

        connection.emit(.text(workspacesChanged([("a", 0)])))
        await waitUntil { model.workspaces.map(\.name) == ["a"] }
        XCTAssertEqual(model.workspaces.map(\.name), ["a"], "the snapshot fills the list without leaving the page")
    }
}
