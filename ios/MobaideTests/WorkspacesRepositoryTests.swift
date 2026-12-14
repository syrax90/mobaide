import XCTest
@testable import Mobaide

@MainActor
final class WorkspacesRepositoryTests: XCTestCase {
    private struct StubAgentTokens: AgentTokenProviding {
        func validToken() async -> AgentToken? { nil }
        func refreshedToken() async -> String? { nil }
    }

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeStack() -> (WorkspacesRepository, AgentEventBus, FakeWebSocketTransportFactory) {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let factory = FakeWebSocketTransportFactory()
        let bus = AgentEventBus(
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore
        )
        let agentAPI = AgentAPI(baseURL: { "https://agent.test" }, tokens: StubAgentTokens())
        let repo = WorkspacesRepository(agentAPI: agentAPI, agentEventBus: bus, sessionManager: harness.sessionManager)
        return (repo, bus, factory)
    }

    private func makeRESTRepo(
        harness: SessionHarness = SessionHarness(userLoggedIn: true, agentConnected: true)
    ) -> WorkspacesRepository {
        let bus = AgentEventBus(
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: FakeWebSocketTransportFactory(), sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore
        )
        let client = HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        let agentAPI = AgentAPI(
            baseURL: { "http://agent.example.com" },
            tokens: FakeAgentTokens(token: AgentToken(value: "tok")),
            client: client
        )
        return WorkspacesRepository(agentAPI: agentAPI, agentEventBus: bus, sessionManager: harness.sessionManager)
    }

    private func workspace(_ name: String) -> String {
        #"{"name":"\#(name)","path":"/\#(name)"}"#
    }

    private func workspacesChanged(_ names: [String]) -> String {
        let payload = names.map { workspace($0) }.joined(separator: ",")
        return #"{"type":"projects.changed","payload":{"projects":[\#(payload)]}}"#
    }

    private func waitFor(
        _ repo: WorkspacesRepository,
        _ predicate: @escaping ([WorkspaceInfo]) -> Bool
    ) async -> [WorkspaceInfo] {
        let deadline = ContinuousClock.now.advanced(by: .seconds(2))
        while ContinuousClock.now < deadline {
            if predicate(repo.currentWorkspaces) { return repo.currentWorkspaces }
            try? await Task.sleep(for: .milliseconds(2))
        }
        return repo.currentWorkspaces
    }

    func testWorkspacesChangedReplacesSnapshot() async throws {
        let (repo, bus, factory) = makeStack()
        repo.start()
        await bus.start()
        let connection = try await factory.connection(1)
        connection.emit(.opened)

        connection.emit(.text(workspacesChanged(["a", "b"])))
        var list = await waitFor(repo) { $0.count == 2 }
        XCTAssertEqual(list.map(\.name), ["a", "b"])

        connection.emit(.text(workspacesChanged(["c"])))
        list = await waitFor(repo) { $0.map(\.name) == ["c"] }
        XCTAssertEqual(list.map(\.name), ["c"], "changed snapshot replaces the whole list")
    }

    func testSeedIfEmptyFetchesOnceThenServesCache() async {
        StubURLProtocol.enqueue(status: 200, body: #"[{"name":"a","path":"/a"},{"name":"b","path":"/b"}]"#)
        let repo = makeRESTRepo()

        let seeded = await repo.seedIfEmpty()
        XCTAssertEqual(seeded.map(\.name), ["a", "b"])
        XCTAssertEqual(repo.currentWorkspaces.map(\.name), ["a", "b"])

        let again = await repo.seedIfEmpty()
        XCTAssertEqual(again.map(\.name), ["a", "b"])
        XCTAssertEqual(StubURLProtocol.requests.count, 1, "seed fetches only while the cache is empty")
    }

    func testLeavingFullyConnectedEmptiesTheListAndTheLinearCache() async throws {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let repo = makeRESTRepo(harness: harness)
        repo.start()
        StubURLProtocol.enqueue(status: 200, body: #"[{"name":"a","path":"/a"}]"#)
        _ = await repo.seedIfEmpty()
        StubURLProtocol.enqueue(status: 200, body: "[]")
        _ = try await repo.linearLabels(workspaceName: "a", forceRefresh: false)
        _ = try await repo.linearLabels(workspaceName: "a", forceRefresh: false)
        XCTAssertEqual(StubURLProtocol.requests.count, 2, "the second label read comes from the cache")

        await harness.sessionManager.agentDisconnect()

        let list = await waitFor(repo) { $0.isEmpty }
        XCTAssertEqual(list.map(\.name), [], "no workspace of the computer before may stay on screen")
        StubURLProtocol.enqueue(status: 200, body: "[]")
        _ = try await repo.linearLabels(workspaceName: "a", forceRefresh: false)
        XCTAssertEqual(
            StubURLProtocol.requests.count, 3,
            "another computer can use the same workspace name, so its labels are read again"
        )
    }

    func testCreateWorkspaceMaps409ToWorkspaceConflictError() async {
        StubURLProtocol.enqueue(status: 409, body: #"{"detail":"Workspace 'p' already exists"}"#)
        let repo = makeRESTRepo()

        do {
            _ = try await repo.createWorkspace(WorkspaceWrite(name: "p", path: "/x"))
            XCTFail("expected WorkspaceConflictError")
        } catch let error as WorkspaceConflictError {
            XCTAssertEqual(error.detail, "Workspace 'p' already exists")
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    func testReorderWritesTheAgentsAnswerIntoTheListWithoutWaitingForTheEcho() async throws {
        let repo = makeRESTRepo()
        StubURLProtocol.enqueue(status: 200, body: "[\(workspace("b")),\(workspace("a"))]")

        let saved = try await repo.reorderWorkspaces(["b", "a"])

        XCTAssertEqual(saved.map(\.name), ["b", "a"])
        XCTAssertEqual(repo.currentWorkspaces.map(\.name), ["b", "a"])
        let body = try JSONDecoder().decode(WorkspaceOrderRequest.self, from: StubURLProtocol.bodies[0])
        XCTAssertEqual(body.names, ["b", "a"])
    }

    /// Saves `b, a` over `a, b`, lands `snapshots` while the PATCH is out, then
    /// lets the answer back; returns the list the repository holds after it.
    private func listAfterALateReorderAnswer(snapshots: [[String]]) async throws -> [String] {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let factory = FakeWebSocketTransportFactory()
        let bus = AgentEventBus(
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore
        )
        let agentAPI = AgentAPI(
            baseURL: { "http://agent.example.com" },
            tokens: FakeAgentTokens(token: AgentToken(value: "tok")),
            client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        )
        let repo = WorkspacesRepository(agentAPI: agentAPI, agentEventBus: bus, sessionManager: harness.sessionManager)
        repo.start()
        await bus.start()
        let connection = try await factory.connection(1)
        connection.emit(.opened)
        connection.emit(.text(workspacesChanged(["a", "b"])))
        _ = await waitFor(repo) { $0.map(\.name) == ["a", "b"] }

        StubURLProtocol.hold = { $0.httpMethod == "PATCH" }
        StubURLProtocol.enqueue(status: 200, body: "[\(workspace("b")),\(workspace("a"))]")
        let save = Task { try await repo.reorderWorkspaces(["b", "a"]) }
        let deadline = ContinuousClock.now.advanced(by: .seconds(2))
        while !StubURLProtocol.requests.contains(where: { $0.httpMethod == "PATCH" }), ContinuousClock.now < deadline {
            try? await Task.sleep(for: .milliseconds(2))
        }
        for names in snapshots {
            connection.emit(.text(workspacesChanged(names)))
            _ = await waitFor(repo) { $0.map(\.name) == names }
        }
        StubURLProtocol.releaseHeld()
        _ = try await save.value
        return repo.currentWorkspaces.map(\.name)
    }

    func testAReorderAnswerDoesNotOverwriteASnapshotThatLandedWhileItWasInFlight() async throws {
        // The save's echo, then `c` created on another device: both are newer
        // than the answer still on its way back.
        let shown = try await listAfterALateReorderAnswer(snapshots: [["b", "a"], ["b", "a", "c"]])
        XCTAssertEqual(shown, ["b", "a", "c"], "a late answer must not drop the newer snapshot")
    }

    func testAReorderAnswerDoesNotUndoANewerSnapshotThatMatchesTheListBeforeTheSave() async throws {
        // The save's echo, then a move back to `a, b` (a later drop, or another
        // device): the agent holds `a, b` now, so the answer `b, a` is stale.
        let shown = try await listAfterALateReorderAnswer(snapshots: [["b", "a"], ["a", "b"]])
        XCTAssertEqual(shown, ["a", "b"], "a late answer must not undo a newer snapshot")
    }
}
