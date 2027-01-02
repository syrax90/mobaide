import XCTest
@testable import Mobaide

/// The "Continue interrupted chats" switch in `AgentSettingsRepository`: the
/// probe that offers it, and the write and its answer.
@MainActor
final class AgentSettingsRepositoryContinueChatsTests: XCTestCase {
    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeRepo() -> AgentSettingsRepository {
        let session = SessionHarness(userLoggedIn: true, agentConnected: true)
        let bus = AgentEventBus(
            webSocketFactory: WebSocketCoreFactory.live(
                transportFactory: FakeWebSocketTransportFactory(), sleeper: RecordingSleeper()
            ),
            sessionManager: session.sessionManager,
            tokenStore: session.tokenStore
        )
        let agentAPI = AgentAPI(
            agent: { RelayRouting.AgentAddress(relayServerURL: "https://relay.test", agentId: "agent-1") },
            tokens: FakeAgentTokens(),
            secure: HTTPBackedAgentChannel(
                client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
            )
        )
        return AgentSettingsRepository(agentAPI: agentAPI, agentEventBus: bus, sessionManager: session.sessionManager)
    }

    func testTheProbeOffersTheSwitchAndASaveKeepsTheAgentsAnswer() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"name":"mobaide","server_version":"0.3.60","protocol_versions":[8],"min_client_version":6,"capabilities":{"agent_settings":{"keep_awake":true,"continue_interrupted_chats":true}}}"#
        )
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"keep_awake":{"enabled":false,"state":"off","message":null},"antigravity":null,"previews":null,"continue_interrupted_chats":{"enabled":true}}"#
        )

        _ = try await repo.probeCapabilities()
        try await repo.setContinueInterruptedChats(true)

        XCTAssertTrue(repo.continueChatsOffered)
        let request = try XCTUnwrap(StubURLProtocol.requests.last)
        XCTAssertEqual(request.httpMethod, "PUT")
        XCTAssertEqual(
            request.url?.absoluteString,
            "https://relay.test/proxy/agent-1/api/agent/settings/continue_interrupted_chats"
        )
        XCTAssertEqual(try WireJSON.decoder().decode(JSONValue.self, from: StubURLProtocol.bodies[1]), ["enabled": true])
        XCTAssertEqual(repo.settings?.continue_interrupted_chats?.enabled, true)
    }

    func testAnAgentWithoutTheSwitchDoesNotOfferIt() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"name":"mobaide","server_version":"0.3.60","protocol_versions":[8],"min_client_version":6,"capabilities":{"agent_settings":{"keep_awake":true}}}"#
        )

        _ = try await repo.probeCapabilities()

        XCTAssertFalse(repo.continueChatsOffered)
    }
}
