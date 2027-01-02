import XCTest
@testable import Mobaide

/// The custom agent types come only from the connected computer: its own list
/// over its API and its `custom_agent_types.changed` events. The list of
/// another computer, or of one that this app left, never shows.
@MainActor
final class CustomAgentTypesRepositoryTests: XCTestCase {
    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    /// The computer that the app is connected to; a test moves it.
    private final class Connection: @unchecked Sendable {
        private let lock = NSLock()
        private var id: String? = "A1"

        var agentId: String? {
            get { lock.withLock { id } }
            set { lock.withLock { id = newValue } }
        }
    }

    private struct Stack {
        let repo: CustomAgentTypesRepository
        let events: AsyncStream<AgentEvent>.Continuation
        let auth: AsyncStream<AuthState>.Continuation
        let connection: Connection
    }

    /// A repository that is connected to the computer `A1`, whose API answers
    /// from `StubURLProtocol`.
    private func makeStack() -> Stack {
        let connection = Connection()
        let (events, eventSink) = AsyncStream.makeStream(of: AgentEvent.self)
        let (states, authSink) = AsyncStream.makeStream(of: AuthState.self)
        let repo = CustomAgentTypesRepository(
            centralAPI: TerminalTestSupport.stubbedCentralAPI(),
            userIdentityStore: SessionHarness(userLoggedIn: true).userIdentityStore,
            agentAPI: AgentAPI(
                baseURL: { "http://agent.example.com" },
                tokens: FakeAgentTokens(token: AgentToken(value: "tok")),
                client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
            ),
            connectedAgentId: { connection.agentId }
        )
        repo.start(agentEvents: events, authStates: states)
        return Stack(repo: repo, events: eventSink, auth: authSink, connection: connection)
    }

    /// The computer sent this list.
    private func receive(_ types: [CustomAgentTypeDto], on stack: Stack) async {
        stack.events.yield(.customAgentTypesChanged(CustomAgentTypesResponse(types: types)))
        await waitUntil("the computer list") { stack.repo.isAgentLocal && stack.repo.currentTypes == types }
    }

    private func version(capabilities: String) throws -> VersionInfoResponse {
        try WireJSON.decoder().decode(VersionInfoResponse.self, from: Data("""
            {"name":"agent","server_version":"1.0.0","protocol_versions":[9],"min_client_version":1,
             "capabilities":\(capabilities)}
            """.utf8))
    }

    private func typeJSON(
        id: String = "ab12cd34ef56",
        name: String = "Aider",
        command: String = "aider --model sonnet",
        updatedAt: String = "2026-07-28T12:00:00Z"
    ) -> String {
        #"{"id":"\#(id)","name":"\#(name)","command":"\#(command)","created_at":"2026-07-28T12:00:00Z","updated_at":"\#(updatedAt)"}"#
    }

    private func waitUntil(
        _ what: String, file: StaticString = #filePath, line: UInt = #line, _ condition: () -> Bool
    ) async {
        let deadline = ContinuousClock.now.advanced(by: .seconds(5))
        while !condition() {
            guard ContinuousClock.now < deadline else {
                return XCTFail("timed out: \(what)", file: file, line: line)
            }
            try? await Task.sleep(for: .milliseconds(2))
        }
    }

    /// A `custom_agent_types.changed` that arrives while a GET is in flight
    /// is newer than the GET's answer, which must not overwrite it.
    func testAnEventDuringARefreshOfTheComputerListWins() async throws {
        let stack = makeStack()
        let repo = stack.repo
        await receive([], on: stack)
        StubURLProtocol.enqueue(
            status: 200, body: #"{"types":[\#(typeJSON(id: "aaaaaaaaaaaa", name: "Old"))]}"#
        )
        StubURLProtocol.hold = { _ in true }

        let refresh = Task { try await repo.refreshAgentTypes() }
        await waitUntil("the GET") { StubURLProtocol.requests.count == 1 }
        stack.events.yield(.customAgentTypesChanged(CustomAgentTypesResponse(types: [makeCustomAgentType()])))
        await waitUntil("the event") { repo.currentTypes.map(\.id) == ["ab12cd34ef56"] }
        StubURLProtocol.releaseHeld()
        try await refresh.value

        XCTAssertEqual(repo.currentTypes.map(\.id), ["ab12cd34ef56"])
        XCTAssertEqual(StubURLProtocol.requests.first?.url?.path, "/api/custom-agent-types")
    }

    /// Another device deletes the type while this device's update is in
    /// flight: the update's answer must not bring the deleted type back.
    func testAnEventDuringAnUpdateOnTheComputerWins() async throws {
        let stack = makeStack()
        let repo = stack.repo
        await receive([makeCustomAgentType()], on: stack)
        StubURLProtocol.enqueue(status: 200, body: typeJSON(id: "ab12cd34ef56", name: "Renamed"))
        StubURLProtocol.hold = { _ in true }

        let update = Task { try await repo.updateType(typeId: "ab12cd34ef56", name: "Renamed", command: "x") }
        await waitUntil("the PATCH") { StubURLProtocol.requests.count == 1 }
        stack.events.yield(.customAgentTypesChanged(CustomAgentTypesResponse(types: [])))
        await waitUntil("the event") { repo.currentTypes.isEmpty }
        StubURLProtocol.releaseHeld()
        _ = try await update.value

        XCTAssertEqual(repo.currentTypes, [])
    }

    // MARK: - The capability of the computer

    /// Without the capability the computer has no custom agent types. The app
    /// asks nobody else for them, the relay neither.
    func testAComputerWithoutTheCapabilityHasNoTypesAndNothingIsAsked() async throws {
        let stack = makeStack()

        await stack.repo.applyAgentCapability(try version(capabilities: #"{"custom_agent_types":{"local":false}}"#))
        try await stack.repo.refreshAgentTypes()

        XCTAssertFalse(stack.repo.isAgentLocal)
        XCTAssertEqual(stack.repo.currentTypes, [])
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    func testTheCapabilityReadsTheListOfTheComputerOneTime() async throws {
        let stack = makeStack()
        let local = try version(capabilities: #"{"custom_agent_types":{"local":true}}"#)
        StubURLProtocol.enqueue(status: 200, body: #"{"types":[\#(typeJSON())]}"#)

        await stack.repo.applyAgentCapability(local)
        await stack.repo.applyAgentCapability(local)

        XCTAssertEqual(stack.repo.currentTypes.map(\.id), ["ab12cd34ef56"])
        XCTAssertEqual(
            StubURLProtocol.requests.map { $0.url?.absoluteString },
            ["http://agent.example.com/api/custom-agent-types"]
        )

        // The computer was downgraded: its list goes.
        await stack.repo.applyAgentCapability(try version(capabilities: "{}"))
        XCTAssertFalse(stack.repo.isAgentLocal)
        XCTAssertEqual(stack.repo.currentTypes, [])
    }

    // MARK: - Refresh

    func testRefreshReplacesTheListWholesale() async throws {
        let stack = makeStack()
        await receive([makeCustomAgentType(), makeCustomAgentType(id: "ffffffffffff", name: "Goose")], on: stack)

        StubURLProtocol.enqueue(status: 200, body: #"{"types":[\#(typeJSON(id: "ffffffffffff", name: "Goose"))]}"#)
        try await stack.repo.refreshAgentTypes()

        XCTAssertEqual(
            stack.repo.currentTypes.map(\.id), ["ffffffffffff"],
            "a refresh replaces the whole snapshot, never merges"
        )
    }

    func testAnAnswerThatLandsAfterASwitchOfTheComputerIsNotApplied() async throws {
        let stack = makeStack()
        await receive([], on: stack)
        let connection = stack.connection
        StubURLProtocol.enqueue(status: 200, body: #"{"types":[\#(typeJSON())]}"#)
        StubURLProtocol.onRequest = { _ in connection.agentId = "A2" }

        try await stack.repo.refreshAgentTypes()

        XCTAssertFalse(stack.repo.isAgentLocal)
        XCTAssertTrue(stack.repo.currentTypes.isEmpty, "the list of one computer must not show for another one")

        connection.agentId = "A1"
        StubURLProtocol.enqueue(status: 201, body: typeJSON())
        let created = try await stack.repo.createType(name: "Aider", command: "aider --model sonnet")

        XCTAssertEqual(created.id, "ab12cd34ef56", "the row is still returned")
        XCTAssertTrue(stack.repo.currentTypes.isEmpty)
    }

    func testLeavingTheConnectedStateForgetsTheList() async {
        let stack = makeStack()
        await receive([makeCustomAgentType()], on: stack)

        stack.auth.yield(.userOnly)
        await waitUntil("the list goes") { stack.repo.currentTypes.isEmpty }

        XCTAssertFalse(stack.repo.isAgentLocal)
    }

    // MARK: - Mutations

    func testCreatePostsAndUpsertsWithoutRelisting() async throws {
        let stack = makeStack()
        await receive([], on: stack)
        StubURLProtocol.enqueue(status: 201, body: typeJSON())
        let created = try await stack.repo.createType(name: "Aider", command: "aider --model sonnet")

        XCTAssertEqual(created.id, "ab12cd34ef56")
        XCTAssertEqual(stack.repo.currentTypes.map(\.id), ["ab12cd34ef56"])
        XCTAssertEqual(StubURLProtocol.requests.count, 1, "the returned row is applied — no follow-up list fetch")
        XCTAssertEqual(StubURLProtocol.requests.first?.httpMethod, "POST")
        XCTAssertEqual(
            StubURLProtocol.requests.first?.url?.absoluteString, "http://agent.example.com/api/custom-agent-types"
        )
        let body = try WireJSON.decoder().decode(JSONValue.self, from: StubURLProtocol.bodies[0])
        XCTAssertEqual(body, ["name": "Aider", "command": "aider --model sonnet"])
    }

    func testUpdatePatchesBothFieldsAndReplacesTheRowInPlace() async throws {
        let stack = makeStack()
        await receive([
            makeCustomAgentType(id: "aaaaaaaaaaaa", name: "First"),
            makeCustomAgentType(),
            makeCustomAgentType(id: "ffffffffffff", name: "Goose"),
        ], on: stack)
        StubURLProtocol.enqueue(status: 200, body: typeJSON(name: "Aider 2", command: "aider --pro", updatedAt: "u2"))

        let updated = try await stack.repo.updateType(typeId: "ab12cd34ef56", name: "Aider 2", command: "aider --pro")

        XCTAssertEqual(updated.name, "Aider 2")
        XCTAssertEqual(StubURLProtocol.requests.first?.httpMethod, "PATCH")
        XCTAssertEqual(StubURLProtocol.requests.first?.url?.path, "/api/custom-agent-types/ab12cd34ef56")
        let body = try WireJSON.decoder().decode(JSONValue.self, from: StubURLProtocol.bodies[0])
        XCTAssertEqual(
            body, ["name": "Aider 2", "command": "aider --pro"],
            "both fields always go on the wire — the server 422s an empty PATCH"
        )
        XCTAssertEqual(stack.repo.currentTypes.map(\.name), ["First", "Aider 2", "Goose"])
    }

    func testDeleteGoesToTheComputerAndDropsTheRow() async throws {
        let stack = makeStack()
        await receive([makeCustomAgentType(), makeCustomAgentType(id: "ffffffffffff", name: "Goose")], on: stack)
        StubURLProtocol.enqueue(status: 204, body: "")

        try await stack.repo.deleteType(typeId: "ab12cd34ef56")

        XCTAssertEqual(StubURLProtocol.requests.map(\.httpMethod), ["DELETE"])
        XCTAssertEqual(
            StubURLProtocol.requests.first?.url?.absoluteString,
            "http://agent.example.com/api/custom-agent-types/ab12cd34ef56"
        )
        XCTAssertEqual(stack.repo.currentTypes.map(\.id), ["ffffffffffff"])
    }
}
