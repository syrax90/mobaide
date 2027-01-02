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

    init(route: AgentRequestRoute, outcomes: [Result<AgentChannelResponse, any Error>] = []) {
        answer = route
        self.outcomes = outcomes
    }

    var sent: [Sent] { lock.withLock { sentStorage } }
    var askedFor: [String] { lock.withLock { askedStorage } }

    func route(agentId: String) -> AgentRequestRoute {
        lock.withLock { askedStorage.append(agentId) }
        return answer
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
/// agent, and nowhere in every other case.
final class AgentAPISecureRouteTests: XCTestCase {
    private static let unavailable = APIError(code: 503, errorBody: SecureRequestChannel.unavailableBody)
    private static let sessionExpired = APIError(code: 401, errorBody: #"{"detail":"Session expired"}"#)

    private func makeAPI(
        _ secure: any AgentRequestSecuring,
        tokens: FakeAgentTokens = FakeAgentTokens(token: AgentToken(value: "tok")),
        relayServerURL: String = "https://relay.test",
        agentId: String = "A1"
    ) -> AgentAPI {
        AgentAPI(
            agent: { RelayRouting.AgentAddress(relayServerURL: relayServerURL, agentId: agentId) },
            tokens: tokens,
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

    func testACallToAPinnedAgentGoesOnTheRequestChannel() async throws {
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
    }

    func testATrailingSlashOfTheRelayURLDoesNotChangeThePath() async throws {
        let secure = FakeRequestSecuring(route: .channel)

        _ = try await makeAPI(secure, relayServerURL: "https://relay.test/").listSessions()

        XCTAssertEqual(secure.sent.map(\.request.path), ["/api/sessions"])
    }

    /// The launch link is the relay's own call: it carries the mobile token
    /// on HTTPS even for a pinned agent, whose grant call takes the channel.
    func testAPreviewLaunchGoesToTheRelayWhileTheGrantTakesTheChannel() async throws {
        StubURLProtocol.reset()
        let grant = #"{"id":"g1","port":5173,"session_id":null,"created_at":"2026-12-15T10:00:00Z","last_used_at":null,"expires_at":"2026-12-15T12:00:00Z"}"#
        let secure = FakeRequestSecuring(
            route: .channel,
            outcomes: [.success(AgentChannelResponse(status: 201, body: Data(grant.utf8)))]
        )
        StubURLProtocol.enqueue(status: 200, body: #"{"url":"https://abc.preview.test/__mobaide/launch?code=c1","expires_in":60}"#)
        let api = makeAPI(secure)
        let relay = PreviewRelayAPI(
            agent: api.agent,
            tokens: api.tokens,
            client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        )

        let created = try await api.createPreview(port: 5173, sessionId: nil)
        let launch = try await relay.launch(grantId: created.id, path: nil)

        XCTAssertEqual(secure.sent.map(\.request.method), ["POST"])
        XCTAssertEqual(secure.sent.map(\.request.path), ["/api/previews"])
        XCTAssertEqual(launch.url, "https://abc.preview.test/__mobaide/launch?code=c1")
        XCTAssertEqual(StubURLProtocol.requests.count, 1)
        let request = try XCTUnwrap(StubURLProtocol.requests.first)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.absoluteString, "https://relay.test/api/preview/agents/A1/grants/g1/launch")
        XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer tok")
    }

    func testABlockedAgentGets503WithTheReasonAndTheCallGoesNowhere() async throws {
        for block in [
            SecureChannelBlock.notEnrolled, .otherAccount, .enrolling, .keysUnreadable, .signedOut, .invalidAgent,
        ] {
            let secure = FakeRequestSecuring(route: .blocked(block))
            let api = makeAPI(secure)

            let error = await apiError { _ = try await api.listSessions() }

            XCTAssertEqual(error?.code, 503, "\(block)")
            XCTAssertEqual(ConflictDetail.stringOrNil(from: try XCTUnwrap(error?.errorBody)), block.message, "\(block)")
            XCTAssertEqual(secure.askedFor, ["A1"])
            XCTAssertTrue(secure.sent.isEmpty, "\(block)")
        }
        XCTAssertEqual(SecureChannelBlock.notEnrolled.message, "This computer accepts only encrypted devices.")
    }

    /// The real router over the real socket factory, with a pin store that has
    /// no pin for the agent: no socket opens, so no byte of the call leaves the
    /// device. The same client calls the computer as soon as the pin is there.
    func testADeviceWithoutAPinSendsNoCallUntilItIsEnrolled() async throws {
        let agent = TestSecureAgent()
        let plain = FakeWebSocketTransportFactory()
        let identity = UserIdentityStore(keychain: InMemoryKeychainStore())
        identity.saveUserSession(accessToken: "token", email: "user@test.local", userId: "user-1", role: "viewer")
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: identity
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "user-1"))
        let factory = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
        )
        let api = makeAPI(SecureRequestRouter(keyring: keyring, transports: factory))

        let list = await apiError { _ = try await api.listSessions() }
        let create = await apiError { _ = try await api.createSession(CreateSessionRequest()) }

        let refused = APIError(code: 503, errorBody: SecureRequestChannel.blockedBody(.notEnrolled))
        XCTAssertEqual(list, refused)
        XCTAssertEqual(create, refused)
        let nothingOpened = await plain.assertNoConnection(beyond: 0)
        XCTAssertTrue(nothingOpened)

        try keyring.pinAgentKey(agent.key.publicKey, userId: "user-1", agentId: "A1", replacing: false)
        async let answer = api.listSessions()
        let socket = try await plain.connection(1)
        XCTAssertEqual(socket.url.absoluteString, "wss://relay.test/relay/ws/secure/A1/requests?token=tok")
        let serving = Task { try await agent.serveRequests(on: socket, agentId: "A1") { _ in (200, []) } }
        defer { serving.cancel() }
        let sessions = try await answer
        XCTAssertEqual(sessions, [])
    }

    func testACallWithNoValidAgentGoesNowhere() async {
        let secure = FakeRequestSecuring(route: .channel)
        let unpaired = AgentAPI(agent: { nil }, tokens: FakeAgentTokens(), secure: secure)
        for api in [unpaired, makeAPI(secure, agentId: "a/b"), makeAPI(secure, agentId: "")] {
            do {
                _ = try await api.listSessions()
                XCTFail("a call with no valid agent was sent")
            } catch {
                XCTAssertTrue(error is AgentURLNotConfiguredError, "\(error)")
            }
        }

        XCTAssertTrue(secure.askedFor.isEmpty)
        XCTAssertTrue(secure.sent.isEmpty)
    }

    /// The path of a workspace name with a "/" would name another resource
    /// after one decoding step.
    func testAPathPartThatHidesASlashSendsNothing() async {
        let secure = FakeRequestSecuring(route: .channel)
        let api = makeAPI(secure)

        let error = await apiError { _ = try await api.getGitItems(workspaceName: "a/b") }

        XCTAssertEqual(error, Self.unavailable)
        XCTAssertTrue(secure.sent.isEmpty)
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
    }

    func testATokenThatIsRefusedAgainEndsWith401AndNoThirdCall() async {
        let rejected: Result<AgentChannelResponse, any Error> = .failure(SecureRequestError.tokenRejected)
        let secure = FakeRequestSecuring(route: .channel, outcomes: [rejected, rejected])
        let api = makeAPI(secure, tokens: FakeAgentTokens(token: AgentToken(value: "old"), refreshResult: "new"))

        let error = await apiError { _ = try await api.listSessions() }

        XCTAssertEqual(error, Self.sessionExpired)
        XCTAssertEqual(secure.sent.count, 2)
    }
}
