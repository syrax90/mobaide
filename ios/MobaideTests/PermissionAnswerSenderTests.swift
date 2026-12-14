import XCTest
@testable import Mobaide

/// The answer to another computer's alert goes to that computer, on a token
/// minted for it, and only while the account still lists that computer.
@MainActor
final class PermissionAnswerSenderTests: XCTestCase {
    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    override func tearDown() {
        StubURLProtocol.reset()
        super.tearDown()
    }

    private let otherComputer = PermissionAction(
        sessionId: "sess-42",
        agentId: "agent-2",
        requestId: "r:3:a1b2c3",
        choice: .deny
    )

    private func makeSender() -> PermissionAnswerSender {
        let harness = AgentHarness(session: SessionHarness(userLoggedIn: true, agentConnected: true))
        let client = HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        return PermissionAnswerSender(
            agentAPI: AgentAPI(baseURL: { "https://relay.example.com/proxy/agent-1" }, tokens: FakeAgentTokens(), client: client),
            centralAPI: harness.centralAPI,
            tokenStore: harness.session.tokenStore,
            userIdentityStore: harness.session.userIdentityStore,
            deviceIdentityStore: harness.deviceIdentityStore
        )
    }

    private func agentList(_ ids: [String]) -> String {
        "[" + ids.map { #"{"agent_id":"\#($0)","name":"\#($0)","online":true,"created_at":"t"}"# }.joined(separator: ",") + "]"
    }

    func testAnAnswerToAnotherComputerGoesThereOnATokenMintedForIt() async throws {
        let sender = makeSender()
        StubURLProtocol.enqueue(status: 200, body: agentList(["agent-1", "agent-2"]))
        StubURLProtocol.enqueue(status: 200, body: #"{"access_token":"minted-2","refresh_token":"r","token_type":"bearer"}"#)
        StubURLProtocol.enqueue(status: 200, body: #"{"answered":true}"#)

        try await sender.send(otherComputer)

        let requests = StubURLProtocol.requests
        XCTAssertEqual(requests.map { $0.url?.absoluteString }, [
            "https://central.example.com/api/agents",
            "https://central.example.com/api/agents/agent-2/token",
            "https://relay.example.com/proxy/agent-2/api/sessions/sess-42/chat/respond",
        ])
        XCTAssertEqual(requests.last?.value(forHTTPHeaderField: "Authorization"), "Bearer minted-2")
    }

    func testAComputerNoLongerListedGetsNoToken() async {
        let sender = makeSender()
        StubURLProtocol.enqueue(status: 200, body: agentList(["agent-1"]))

        do {
            try await sender.send(otherComputer)
            XCTFail("a computer removed since its alert cannot be answered")
        } catch {
            XCTAssertTrue(error is ComputerNotPairedError, "\(error)")
        }

        XCTAssertEqual(StubURLProtocol.requests.map { $0.url?.absoluteString }, ["https://central.example.com/api/agents"])
    }
}
