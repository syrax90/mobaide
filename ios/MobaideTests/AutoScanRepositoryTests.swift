import XCTest
@testable import Mobaide

@MainActor
final class AutoScanRepositoryTests: XCTestCase {
    private struct StubAgentTokens: AgentTokenProviding {
        func validToken() async -> AgentToken? { nil }
        func refreshedToken() async -> String? { nil }
    }

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeWsClient(factory: FakeWebSocketTransportFactory = FakeWebSocketTransportFactory()) -> AutoScanWsClient {
        AutoScanWsClient(
            webSocketFactory: .live(transportFactory: factory, sleeper: RecordingSleeper()),
            urlProvider: { "ws://host/ws/autoscan?token=t" },
            isAuthenticated: { true }
        )
    }

    private func makeBusStack() -> (AutoScanRepository, AgentEventBus, FakeWebSocketTransportFactory) {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let factory = FakeWebSocketTransportFactory()
        let bus = AgentEventBus(
            webSocketFactory: .live(transportFactory: factory, sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore
        )
        let agentAPI = AgentAPI(baseURL: { "https://agent.test" }, tokens: StubAgentTokens())
        let repo = AutoScanRepository(agentAPI: agentAPI, agentEventBus: bus, wsClient: makeWsClient(), sessionManager: harness.sessionManager)
        return (repo, bus, factory)
    }

    private func makeRESTRepo(
        harness: SessionHarness = SessionHarness(userLoggedIn: true, agentConnected: true)
    ) -> AutoScanRepository {
        let bus = AgentEventBus(
            webSocketFactory: .live(transportFactory: FakeWebSocketTransportFactory(), sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore
        )
        let client = HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        let agentAPI = AgentAPI(
            baseURL: { "http://agent.example.com" },
            tokens: FakeAgentTokens(token: AgentToken(value: "tok")),
            client: client
        )
        return AutoScanRepository(agentAPI: agentAPI, agentEventBus: bus, wsClient: makeWsClient(), sessionManager: harness.sessionManager)
    }

    private func statusFrame(name: String, status: String) -> String {
        #"{"type":"autoscan.status","payload":{"project_name":"\#(name)","status":"\#(status)","started_at":1.5,"last_activity_at":1.5}}"#
    }

    private func listChangedFrame(_ scans: [(name: String, status: String)]) -> String {
        let items = scans
            .map { #"{"project_name":"\#($0.name)","status":"\#($0.status)","started_at":1.5,"last_activity_at":1.5}"# }
            .joined(separator: ",")
        return #"{"type":"autoscan.list.changed","payload":{"scans":[\#(items)],"max_scans":5}}"#
    }

    private func waitFor(
        _ repo: AutoScanRepository,
        _ predicate: @escaping (AutoScanListResponse) -> Bool
    ) async -> AutoScanListResponse {
        let deadline = ContinuousClock.now.advanced(by: .seconds(2))
        while ContinuousClock.now < deadline {
            if predicate(repo.currentList) { return repo.currentList }
            try? await Task.sleep(for: .milliseconds(2))
        }
        return repo.currentList
    }

    // MARK: - Bus reconciliation

    func testAutoScanListChangedReplacesWholeList() async throws {
        let (repo, bus, factory) = makeBusStack()
        repo.start()
        await bus.start()
        let conn = try await factory.connection(1)
        conn.emit(.opened)

        conn.emit(.text(listChangedFrame([(name: "a", status: "scanning"), (name: "b", status: "idle")])))
        let list = await waitFor(repo) { $0.scans.count == 2 }
        XCTAssertEqual(list.scans.map(\.workspace_name), ["a", "b"])
    }

    func testAutoScanStatusReplacesMatchingInstanceInPlace() async throws {
        let (repo, bus, factory) = makeBusStack()
        repo.start()
        await bus.start()
        let conn = try await factory.connection(1)
        conn.emit(.opened)
        conn.emit(.text(listChangedFrame([(name: "a", status: "scanning"), (name: "b", status: "scanning")])))
        _ = await waitFor(repo) { $0.scans.count == 2 }

        conn.emit(.text(statusFrame(name: "a", status: "idle")))
        let list = await waitFor(repo) { $0.scans.first { $0.workspace_name == "a" }?.status == "idle" }
        XCTAssertEqual(list.scans.first { $0.workspace_name == "a" }?.status, "idle")
        XCTAssertEqual(list.scans.first { $0.workspace_name == "b" }?.status, "scanning")
    }

    // MARK: - REST seed + mutations

    func testRefreshSeedsFromRESTAndExposesPrompt() async {
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"scans":[{"project_name":"a","status":"scanning","started_at":1.5,"last_activity_at":1.5}],"max_scans":5,"auto_scan_prompt":"do it"}"#
        )
        let repo = makeRESTRepo()
        let list = await repo.refresh()
        XCTAssertEqual(list.scans.map(\.workspace_name), ["a"])
        XCTAssertEqual(repo.autoScanPrompt, "do it")
    }

    func testLeavingFullyConnectedEmptiesTheList() async {
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"scans":[{"project_name":"a","status":"scanning","started_at":1.5,"last_activity_at":1.5}],"max_scans":5}"#
        )
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let repo = makeRESTRepo(harness: harness)
        repo.start()
        _ = await repo.refresh()
        XCTAssertEqual(repo.currentScans.map(\.workspace_name), ["a"])

        await harness.sessionManager.agentDisconnect()

        let list = await waitFor(repo) { $0.scans.isEmpty }
        XCTAssertEqual(list.scans.map(\.workspace_name), [], "no scan of the computer before may stay on screen")
    }

    func testStartScanAddsOptimisticPlaceholder() async throws {
        StubURLProtocol.enqueue(status: 200, body: "{}")
        let repo = makeRESTRepo()
        try await repo.startScan(workspaceName: "p")
        XCTAssertEqual(repo.currentScans.map(\.workspace_name), ["p"])
        XCTAssertEqual(repo.currentScans.first?.status, "starting")
    }

    func testStartScan409MapsToAlreadyRunningAndRollsBack() async {
        StubURLProtocol.enqueue(status: 409, body: "{}")
        let repo = makeRESTRepo()
        do {
            try await repo.startScan(workspaceName: "p")
            XCTFail("expected alreadyRunning")
        } catch AutoScanStartError.alreadyRunning(let name) {
            XCTAssertEqual(name, "p")
        } catch {
            XCTFail("unexpected error \(error)")
        }
        XCTAssertTrue(repo.currentScans.isEmpty, "optimistic placeholder must roll back")
    }

    func testStopScanRemovesThenRollsBackOnError() async throws {
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"scans":[{"project_name":"p1","status":"scanning","started_at":1.5,"last_activity_at":1.5},{"project_name":"p2","status":"scanning","started_at":1.5,"last_activity_at":1.5}],"max_scans":5}"#
        )
        let repo = makeRESTRepo()
        _ = await repo.refresh()
        XCTAssertEqual(repo.currentScans.count, 2)

        StubURLProtocol.enqueue(status: 500, body: "down")
        do {
            try await repo.stopScan(workspaceName: "p1")
            XCTFail("expected stop to throw")
        } catch {}
        XCTAssertEqual(Set(repo.currentScans.map(\.workspace_name)), ["p1", "p2"], "stop must roll back on error")
    }

    func testRunNowReconcilesNextScanAtFromResponse() async throws {
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"scans":[{"project_name":"p","status":"scanning","started_at":1.5,"last_activity_at":1.5,"next_scan_at":"T1"}],"max_scans":5}"#
        )
        let repo = makeRESTRepo()
        _ = await repo.refresh()

        StubURLProtocol.enqueue(status: 200, body: #"{"ok":true,"project_name":"p","next_scan_at":"T2"}"#)
        let response = try await repo.runNow(workspaceName: "p")
        XCTAssertEqual(response.next_scan_at, "T2")
        XCTAssertEqual(repo.currentScans.first?.next_scan_at, "T2")
    }

    // MARK: - Mutation answers after a computer switch

    private func scansBody(_ scans: [(name: String, next: String)]) -> String {
        let items = scans
            .map { #"{"project_name":"\#($0.name)","status":"scanning","started_at":1.5,"last_activity_at":1.5,"next_scan_at":"\#($0.next)"}"# }
            .joined(separator: ",")
        return #"{"scans":[\#(items)],"max_scans":5}"#
    }

    /// Seeds computer A's list, holds the mutation at `path` in flight,
    /// switches to computer B (seeded with `listB`), then lets A's
    /// `answer` land. Returns what the mutation returned or threw.
    private func mutateAcrossComputerSwitch<T: Sendable>(
        path: String,
        listA: String,
        answer: (status: Int, body: String),
        listB: String,
        _ mutation: @escaping @MainActor (AutoScanRepository) async throws -> T
    ) async -> (repo: AutoScanRepository, result: Result<T, Error>, toasts: StreamCollector<AutoScanUiError>) {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let repo = makeRESTRepo(harness: harness)
        repo.start()
        StubURLProtocol.enqueue(status: 200, body: listA)
        _ = await repo.refresh()
        XCTAssertFalse(repo.currentScans.isEmpty)
        let toasts = StreamCollector(repo.errors())

        StubURLProtocol.enqueue(status: answer.status, body: answer.body)
        StubURLProtocol.hold = { $0.url?.path == path }
        let pending = Task { try await mutation(repo) }
        await waitUntil { StubURLProtocol.requests.contains { $0.url?.path == path } }

        await harness.sessionManager.agentDisconnect()
        _ = await waitFor(repo) { $0.scans.isEmpty }
        StubURLProtocol.enqueue(status: 200, body: listB)
        _ = await repo.refresh()

        StubURLProtocol.releaseHeld()
        let result: Result<T, Error>
        do {
            result = .success(try await pending.value)
        } catch {
            result = .failure(error)
        }
        return (repo, result, toasts)
    }

    func testStartScan409AfterAComputerSwitchKeepsTheNextListAndStillThrows() async {
        let (repo, result, toasts) = await mutateAcrossComputerSwitch(
            path: "/api/autoscan/start",
            listA: scansBody([(name: "a", next: "T1")]),
            answer: (409, "{}"),
            listB: scansBody([(name: "b", next: "TB")])
        ) { try await $0.startScan(workspaceName: "p") }

        guard case .failure(AutoScanStartError.alreadyRunning(let name)) = result else {
            return XCTFail("expected alreadyRunning, got \(result)")
        }
        XCTAssertEqual(name, "p")
        XCTAssertEqual(repo.currentScans.map(\.workspace_name), ["b"], "the rollback must not restore the list of the computer before")
        let noToast = await toasts.expectNoElement(within: .milliseconds(200))
        XCTAssertTrue(noToast, "no toast for a mutation of the computer before")
    }

    func testStartScan400AfterAComputerSwitchKeepsTheNextListAndStillThrows() async {
        let (repo, result, toasts) = await mutateAcrossComputerSwitch(
            path: "/api/autoscan/start",
            listA: scansBody([(name: "a", next: "T1")]),
            answer: (400, #"{"detail":"bad prompt"}"#),
            listB: scansBody([(name: "b", next: "TB")])
        ) { try await $0.startScan(workspaceName: "p") }

        guard case .failure(AutoScanStartError.rejected) = result else {
            return XCTFail("expected rejected, got \(result)")
        }
        XCTAssertEqual(repo.currentScans.map(\.workspace_name), ["b"], "the restore must not bring back the list of the computer before")
        let noToast = await toasts.expectNoElement(within: .milliseconds(200))
        XCTAssertTrue(noToast)
    }

    func testStopScanFailureAfterAComputerSwitchKeepsTheNextListAndStillThrows() async {
        let (repo, result, toasts) = await mutateAcrossComputerSwitch(
            path: "/api/autoscan/stop",
            listA: scansBody([(name: "a", next: "T1"), (name: "a2", next: "T1")]),
            answer: (500, "down"),
            listB: scansBody([(name: "b", next: "TB")])
        ) { try await $0.stopScan(workspaceName: "a") }

        guard case .failure = result else { return XCTFail("expected stop to throw") }
        XCTAssertEqual(repo.currentScans.map(\.workspace_name), ["b"], "the rollback must not restore the list of the computer before")
        let noToast = await toasts.expectNoElement(within: .milliseconds(200))
        XCTAssertTrue(noToast, "no toast for a mutation of the computer before")
    }

    func testRunNow404AfterAComputerSwitchKeepsTheSameNamedScanOfTheNextComputer() async {
        let (repo, result, toasts) = await mutateAcrossComputerSwitch(
            path: "/api/autoscan/run-now",
            listA: scansBody([(name: "p", next: "T1")]),
            answer: (404, "{}"),
            listB: scansBody([(name: "p", next: "TB"), (name: "b", next: "TB")])
        ) { try await $0.runNow(workspaceName: "p") }

        guard case .failure(let error as APIError) = result, error.code == 404 else {
            return XCTFail("expected the 404 to be rethrown, got \(result)")
        }
        XCTAssertEqual(repo.currentScans.map(\.workspace_name), ["p", "b"], "a 404 of the computer before must not drop a row of the next one")
        let noToast = await toasts.expectNoElement(within: .milliseconds(200))
        XCTAssertTrue(noToast, "no toast for a mutation of the computer before")
    }

    func testRunNowAnswerAfterAComputerSwitchIsReturnedButNotWritten() async {
        let (repo, result, _) = await mutateAcrossComputerSwitch(
            path: "/api/autoscan/run-now",
            listA: scansBody([(name: "p", next: "T1")]),
            answer: (200, #"{"ok":true,"project_name":"p","next_scan_at":"T2"}"#),
            listB: scansBody([(name: "p", next: "TB")])
        ) { try await $0.runNow(workspaceName: "p") }

        guard case .success(let response) = result else { return XCTFail("expected success, got \(result)") }
        XCTAssertEqual(response.next_scan_at, "T2", "the caller still gets the answer")
        XCTAssertEqual(repo.currentScans.first?.next_scan_at, "TB", "next_scan_at of the computer before must not land on the next one")
    }

    // MARK: - Detail-frame delegation

    func testObserveDetailFramesConnectsWithWorkspaceAndResume() async throws {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let bus = AgentEventBus(
            webSocketFactory: .live(transportFactory: FakeWebSocketTransportFactory(), sleeper: RecordingSleeper()),
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore
        )
        let agentAPI = AgentAPI(baseURL: { "https://agent.test" }, tokens: StubAgentTokens())
        let wsFactory = FakeWebSocketTransportFactory()
        let repo = AutoScanRepository(agentAPI: agentAPI, agentEventBus: bus, wsClient: makeWsClient(factory: wsFactory), sessionManager: harness.sessionManager)

        let collector = StreamCollector(repo.observeDetailFrames(workspace: "p", resume: ["p": 9]))
        let conn = try await wsFactory.connection(1)
        conn.emit(.opened)
        _ = try await collector.next()

        let sent = try XCTUnwrap(conn.sentTexts.first)
        let object = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(sent.utf8)) as? [String: Any])
        XCTAssertEqual(object["subscribe"] as? [String], ["p"])
        let resume = try XCTUnwrap(object["resume_from_seq"] as? [String: Any])
        XCTAssertEqual((resume["p"] as? NSNumber)?.int64Value, 9)
    }
}
