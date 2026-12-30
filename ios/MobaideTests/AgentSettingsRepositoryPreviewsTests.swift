import XCTest
@testable import Mobaide

/// The "Allow previews" switch in `AgentSettingsRepository`: the probe that
/// offers it, the write and its answer, and the refusal that gets its own text.
@MainActor
final class AgentSettingsRepositoryPreviewsTests: XCTestCase {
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
            client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self])),
            secure: nil
        )
        return AgentSettingsRepository(agentAPI: agentAPI, agentEventBus: bus, sessionManager: session.sessionManager)
    }

    func testTheProbeOffersTheSwitchAndASaveKeepsTheAgentsAnswer() async throws {
        let repo = makeRepo()
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"name":"mobaide","server_version":"0.3.60","protocol_versions":[8],"min_client_version":6,"capabilities":{"preview":true,"agent_settings":{"keep_awake":true,"previews":true}}}"#
        )
        StubURLProtocol.enqueue(
            status: 200,
            body: #"{"keep_awake":{"enabled":false,"state":"off","message":null},"antigravity":null,"previews":{"allowed":false}}"#
        )

        let found = try await repo.probeCapabilities()
        try await repo.setPreviewsAllowed(false)

        XCTAssertTrue(found.previews)
        XCTAssertTrue(repo.previewsSettingOffered)
        let request = try XCTUnwrap(StubURLProtocol.requests.last)
        XCTAssertEqual(request.httpMethod, "PUT")
        XCTAssertEqual(request.url?.absoluteString, "https://relay.test/proxy/agent-1/api/agent/settings/previews")
        XCTAssertEqual(try WireJSON.decoder().decode(JSONValue.self, from: StubURLProtocol.bodies[1]), ["allowed": false])
        XCTAssertEqual(repo.settings?.previews, PreviewsSettings(allowed: false))
    }

    func testOnlyASecureChannelRefusalIsToldApartFromOtherSaveFailures() async {
        let repo = makeRepo()
        let cases: [(status: Int, body: String, secureChannel: Bool)] = [
            (403, #"{"detail":{"code":"secure_channel_required","message":"Use the secure channel."}}"#, true),
            (500, #"{"detail":{"code":"storage_error","message":"Could not write."}}"#, false),
            (502, "", false),
        ]
        for (status, body, secureChannel) in cases {
            StubURLProtocol.reset()
            StubURLProtocol.enqueue(status: status, body: body)

            do {
                try await repo.setPreviewsAllowed(true)
                XCTFail("expected HTTP \(status) to throw")
            } catch {
                XCTAssertEqual(PreviewCopy.errorCode(error) == "secure_channel_required", secureChannel, "HTTP \(status)")
            }
        }
        XCTAssertNil(repo.settings, "a refused save changes nothing")
    }
}
