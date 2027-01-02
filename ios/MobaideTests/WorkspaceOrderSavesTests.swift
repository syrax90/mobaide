import XCTest
@testable import Mobaide

/// The tree's workspace-order saves pick the agent's path when a save runs, not
/// when it was dropped: the connected agent's API follows the live connection.
@MainActor
final class WorkspaceOrderSavesTests: XCTestCase {
    @MainActor
    private final class Connection {
        var agentId: String? = "a1"
    }

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    func testASaveQueuedBeforeAnAgentSwitchReachesItsAgentThroughItsOwnChannel() async throws {
        let harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        let factory = FakeWebSocketTransportFactory()
        let client = HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        let workspacesRepository = WorkspacesRepository(
            agentAPI: AgentAPI(
                baseURL: { "https://agent.test" },
                tokens: FakeAgentTokens(token: AgentToken(value: "tok")),
                client: client
            ),
            agentEventBus: AgentEventBus(
                webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
                sessionManager: harness.sessionManager,
                tokenStore: harness.tokenStore
            ),
            sessionManager: harness.sessionManager
        )
        let channels = OtherAgentChannels(
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
            authStates: { AsyncStream { $0.finish() } },
            isAuthenticated: { true },
            relayServerURL: { "https://relay.example.com" },
            mintToken: { _ in "minted" },
            secure: HTTPBackedAgentChannel(client: client)
        )
        let connection = Connection()
        let saves = WorkspaceOrderSaves(
            workspacesRepository: workspacesRepository,
            otherAgentChannels: channels,
            connectedAgentId: { connection.agentId }
        )
        StubURLProtocol.hold = { $0.httpMethod == "PATCH" }
        StubURLProtocol.enqueue(status: 200, body: "[]")
        StubURLProtocol.enqueue(status: 200, body: "[]")

        let earlier = saves.save(agentId: "c3", names: ["q", "p"])
        let deadline = ContinuousClock.now.advanced(by: .seconds(2))
        while !StubURLProtocol.requests.contains(where: { $0.httpMethod == "PATCH" }), ContinuousClock.now < deadline {
            try? await Task.sleep(for: .milliseconds(2))
        }
        // Dropped while a1 is the connected agent, behind the save above.
        let queued = saves.save(agentId: "a1", names: ["y", "x"])
        // The user switches to another computer while it waits.
        connection.agentId = "b2"
        StubURLProtocol.hold = nil
        StubURLProtocol.releaseHeld()
        let earlierFailure = await earlier.value
        let queuedFailure = await queued.value

        XCTAssertNil(earlierFailure)
        XCTAssertNil(queuedFailure)
        XCTAssertEqual(
            StubURLProtocol.requests.filter { $0.httpMethod == "PATCH" }.map { $0.url?.absoluteString },
            [
                "https://relay.example.com/proxy/c3/api/projects/order",
                "https://relay.example.com/proxy/a1/api/projects/order",
            ],
            "the queued save must reach a1 through its own channel, not the connected agent's API"
        )
    }
}
