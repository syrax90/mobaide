import XCTest
@testable import Mobaide

/// The request channels as `AgentAPI` sees them: a fixed route answer and a
/// record of every call that went onto a channel.
private final class FakeRequestSecuring: AgentRequestSecuring, @unchecked Sendable {
    struct Sent: Equatable {
        let request: AgentChannelRequest
        let agentId: String
        let relayServerURL: String
        let token: String
    }

    private let lock = NSLock()
    private let answer: AgentRequestRoute
    private var outcomes: [Result<AgentChannelResponse, any Error>]
    private var sentStorage: [Sent] = []
    private var askedStorage: [String] = []
    private var ids = 0
    private var plaintextHeld = false
    private var plaintextAnswersStorage: [Bool] = []

    init(route: AgentRequestRoute, outcomes: [Result<AgentChannelResponse, any Error>] = []) {
        answer = route
        self.outcomes = outcomes
    }

    var sent: [Sent] { lock.withLock { sentStorage } }
    var askedFor: [String] { lock.withLock { askedStorage } }
    /// `refused` of each proxy answer that `AgentAPI` reported.
    var plaintextAnswers: [Bool] { lock.withLock { plaintextAnswersStorage } }

    func route(agentId: String) -> AgentRequestRoute {
        lock.withLock { askedStorage.append(agentId) }
        return answer
    }

    /// Holds the agent from a refusal to the next answer, as `StrictModeGate` does inside its 30 s.
    func claimPlaintextAttempt(agentId: String) -> Bool {
        lock.withLock { !plaintextHeld }
    }

    func notePlaintextAnswer(agentId: String, refused: Bool) {
        lock.withLock {
            plaintextAnswersStorage.append(refused)
            plaintextHeld = refused
        }
    }

    func newRequestId() -> String {
        lock.withLock {
            ids += 1
            return "request-\(ids)"
        }
    }

    func send(
        _ request: AgentChannelRequest,
        agentId: String,
        relayServerURL: String,
        token: String
    ) async throws -> AgentChannelResponse {
        let outcome = lock.withLock { () -> Result<AgentChannelResponse, any Error> in
            sentStorage.append(Sent(request: request, agentId: agentId, relayServerURL: relayServerURL, token: token))
            return outcomes.isEmpty
                ? .success(AgentChannelResponse(status: 200, body: Data("[]".utf8)))
                : outcomes.removeFirst()
        }
        return try outcome.get()
    }
}

/// Where `AgentAPI` sends an agent API call: the request channel for a pinned
/// agent, the relay's proxy route only when no account on this device pinned
/// the agent, and nowhere in every other case.
final class AgentAPISecureRouteTests: XCTestCase {
    private static let unavailable = APIError(code: 503, errorBody: SecureRequestChannel.unavailableBody)
    private static let sessionExpired = APIError(code: 401, errorBody: #"{"detail":"Session expired"}"#)

    private var client: HTTPClient!

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        client = HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
    }

    private func makeAPI(
        _ secure: FakeRequestSecuring,
        tokens: FakeAgentTokens = FakeAgentTokens(token: AgentToken(value: "tok"))
    ) -> AgentAPI {
        AgentAPI(
            agent: { RelayRouting.AgentAddress(relayServerURL: "https://relay.test", agentId: "A1") },
            tokens: tokens,
            client: client,
            secure: secure
        )
    }

    private func apiError(of call: () async throws -> Void) async -> APIError? {
        do {
            try await call()
            return nil
        } catch {
            return error as? APIError
        }
    }

    func testACallToAPinnedAgentGoesOnTheRequestChannelAndNeverOnTheProxyRoute() async throws {
        let secure = FakeRequestSecuring(route: .channel)
        let api = makeAPI(secure)

        let sessions = try await api.listSessions()
        try await api.deleteSession(sessionId: "a b", force: true)

        XCTAssertEqual(sessions, [])
        XCTAssertEqual(
            secure.sent,
            [
                .init(
                    request: AgentChannelRequest(requestId: "request-1", method: "GET", path: "/api/sessions"),
                    agentId: "A1", relayServerURL: "https://relay.test", token: "tok"
                ),
                .init(
                    request: AgentChannelRequest(
                        requestId: "request-2", method: "DELETE", path: "/api/sessions/a b", query: ["force": "true"]
                    ),
                    agentId: "A1", relayServerURL: "https://relay.test", token: "tok"
                ),
            ]
        )
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    func testAnAgentThatNoAccountPinnedKeepsTheProxyRoute() async throws {
        StubURLProtocol.enqueue(status: 200, body: "[]")
        let secure = FakeRequestSecuring(route: .proxy)

        _ = try await makeAPI(secure).listSessions()

        let request = try XCTUnwrap(StubURLProtocol.requests.first)
        XCTAssertEqual(request.url?.absoluteString, "https://relay.test/proxy/A1/api/sessions")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer tok")
        XCTAssertEqual(secure.askedFor, ["A1"])
        XCTAssertTrue(secure.sent.isEmpty)
    }

    /// The launch link is the relay's own call: it carries the mobile token
    /// on HTTPS even for a pinned agent, whose grant call takes the channel.
    func testAPreviewLaunchGoesToTheRelayWhileTheGrantTakesTheChannel() async throws {
        let grant = #"{"id":"g1","port":5173,"session_id":null,"created_at":"2026-12-15T10:00:00Z","last_used_at":null,"expires_at":"2026-12-15T12:00:00Z"}"#
        let secure = FakeRequestSecuring(
            route: .channel,
            outcomes: [.success(AgentChannelResponse(status: 201, body: Data(grant.utf8)))]
        )
        StubURLProtocol.enqueue(status: 200, body: #"{"url":"https://abc.preview.test/__mobaide/launch?code=c1","expires_in":60}"#)
        let api = makeAPI(secure)

        let created = try await api.createPreview(port: 5173, sessionId: nil)
        let launch = try await api.launchPreview(grantId: created.id, path: nil)

        XCTAssertEqual(secure.sent.map(\.request.method), ["POST"])
        XCTAssertEqual(secure.sent.map(\.request.path), ["/api/previews"])
        XCTAssertEqual(launch.url, "https://abc.preview.test/__mobaide/launch?code=c1")
        XCTAssertEqual(StubURLProtocol.requests.count, 1)
        let request = try XCTUnwrap(StubURLProtocol.requests.first)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.absoluteString, "https://relay.test/api/preview/agents/A1/grants/g1/launch")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer tok")
    }

    func testABlockedAgentGets503AndTheCallGoesNowhere() async {
        let secure = FakeRequestSecuring(route: .blocked)
        let api = makeAPI(secure)

        let error = await apiError { _ = try await api.listSessions() }

        XCTAssertEqual(error, Self.unavailable)
        XCTAssertTrue(secure.sent.isEmpty)
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    /// Also when the agent would be on the proxy route: a call that this
    /// client cannot read as a call to its own agent is never sent.
    func testACallThatIsNotExactlyACallToThisAgentGoesNowhere() async {
        let secure = FakeRequestSecuring(route: .proxy)
        let tokens = FakeAgentTokens(token: AgentToken(value: "tok"))
        let apis = [
            // The base URL names another agent than the one of this client.
            AgentAPI(
                baseURL: { "https://relay.test/proxy/A2" },
                tokens: tokens,
                client: client,
                secure: secure,
                agent: { RelayRouting.AgentAddress(relayServerURL: "https://relay.test", agentId: "A1") }
            ),
            // No agent as a value: the URL is read strictly.
            AgentAPI(baseURL: { "https://relay.test/proxy/a%2Fb" }, tokens: tokens, client: client, secure: secure),
            AgentAPI(baseURL: { "https://relay.test" }, tokens: tokens, client: client, secure: secure),
        ]

        for api in apis {
            let error = await apiError { _ = try await api.listSessions() }
            XCTAssertEqual(error, Self.unavailable)
        }

        XCTAssertTrue(secure.askedFor.isEmpty)
        XCTAssertTrue(secure.sent.isEmpty)
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    func testASessionIDThatCouldChangeThePathSendsNothing() async {
        let secure = FakeRequestSecuring(route: .channel)
        let api = makeAPI(secure)

        for sessionId in ["a/b", "a?b", "a#b", "a\nb", ""] {
            do {
                try await api.deleteSession(sessionId: sessionId)
                XCTFail("\(sessionId.debugDescription) was sent")
            } catch {
                XCTAssertTrue(error is InvalidWireID, "\(sessionId.debugDescription): \(error)")
            }
        }

        XCTAssertTrue(secure.sent.isEmpty)
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    /// The agent runs a request ID one time only. A refused token means that
    /// the connection never opened, so the same ID goes out again, one time.
    func testARefusedTokenGetsOneRefreshAndTheSameRequestIDAgain() async throws {
        let secure = FakeRequestSecuring(route: .channel, outcomes: [.failure(SecureRequestError.tokenRejected)])
        let tokens = FakeAgentTokens(token: AgentToken(value: "old"), refreshResult: "new")

        _ = try await makeAPI(secure, tokens: tokens).listSessions()

        XCTAssertEqual(secure.sent.map(\.token), ["old", "new"])
        XCTAssertEqual(secure.sent.map(\.request.requestId), ["request-1", "request-1"])
        XCTAssertEqual(tokens.refreshedTokenCallCount, 1)
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    func testATokenThatIsRefusedAgainEndsWith401AndNoThirdCall() async {
        let rejected: Result<AgentChannelResponse, any Error> = .failure(SecureRequestError.tokenRejected)
        let secure = FakeRequestSecuring(route: .channel, outcomes: [rejected, rejected])
        let api = makeAPI(secure, tokens: FakeAgentTokens(token: AgentToken(value: "old"), refreshResult: "new"))

        let error = await apiError { _ = try await api.listSessions() }

        XCTAssertEqual(error, Self.sessionExpired)
        XCTAssertEqual(secure.sent.count, 2)
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }

    /// PROTOCOL.md "Secure channel strict mode": `403` `secure_channel_required`
    /// on the proxy route holds the agent, and the calls in the hold get the
    /// same answer from this device. Only a success or that refusal goes to the
    /// gate. Both refusals carry the text for the user, not the code.
    func testAStrictModeRefusalOfTheProxyRouteHoldsTheNextCallsWithoutTheNetwork() async {
        let secure = FakeRequestSecuring(route: .proxy)
        let api = makeAPI(secure)
        StubURLProtocol.enqueue(status: 404, body: #"{"detail":"Session not found"}"#)
        StubURLProtocol.enqueue(status: 200, body: "[]")
        StubURLProtocol.enqueue(status: 403, body: #"{"detail":"secure_channel_required"}"#)

        let notFound = await apiError { _ = try await api.listSessions() }
        let served = await apiError { _ = try await api.listSessions() }
        let refused = await apiError { _ = try await api.listSessions() }
        let held = await apiError { _ = try await api.listSessions() }

        XCTAssertEqual(notFound?.code, 404)
        XCTAssertNil(served)
        XCTAssertEqual(refused, StrictModeGate.refusedError)
        XCTAssertEqual(held, StrictModeGate.refusedError)
        XCTAssertEqual(ConflictDetail.stringOrNil(from: held?.errorBody ?? ""), SecureChannelCopy.encryptedOnly)
        XCTAssertEqual(StubURLProtocol.requests.count, 3)
        XCTAssertEqual(secure.plaintextAnswers, [false, true])
    }
}
