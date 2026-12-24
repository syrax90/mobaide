import XCTest
@testable import Mobaide

/// The channels to the account's other agents. Each uses a token minted for
/// its own agent and kept in memory only, so these tests pin when that token
/// is reused, minted again or forgotten, and when a socket opens or closes.
@MainActor
final class OtherAgentChannelsTests: XCTestCase {
    /// Hands out a new token on every mint, each valid for an hour from the
    /// injected clock.
    private final class Mint: @unchecked Sendable {
        private let lock = NSLock()
        private var issuedStorage: [String] = []
        private var nowStorage = Date(timeIntervalSince1970: 1_800_000_000)

        var issued: [String] { lock.withLock { issuedStorage } }
        var now: Date { lock.withLock { nowStorage } }

        func advance(by seconds: TimeInterval) {
            lock.withLock { nowStorage += seconds }
        }

        func mint() -> String {
            lock.withLock {
                let exp = Int64(nowStorage.timeIntervalSince1970) + 3600
                let payload = #"{"exp":\#(exp),"n":\#(issuedStorage.count)}"#
                let token = "\(TestJWT.base64URL(#"{"alg":"none"}"#)).\(TestJWT.base64URL(payload)).sig"
                issuedStorage.append(token)
                return token
            }
        }
    }

    private struct Stack {
        let channels: OtherAgentChannels
        let factory: FakeWebSocketTransportFactory
        let sleeper: ManualSleeper
        let mint: Mint
        let auth: AsyncStream<AuthState>.Continuation
    }

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
    }

    private func makeStack(
        transports: (FakeWebSocketTransportFactory) -> any WebSocketTransportFactory = { $0 },
        secure: (any AgentRequestSecuring)? = nil
    ) -> Stack {
        let factory = FakeWebSocketTransportFactory()
        let sleeper = ManualSleeper()
        let mint = Mint()
        let (states, auth) = AsyncStream.makeStream(of: AuthState.self)
        let channels = OtherAgentChannels(
            webSocketFactory: .live(transportFactory: transports(factory), sleeper: RecordingSleeper()),
            authStates: { states },
            isAuthenticated: { true },
            relayServerURL: { "https://relay.example.com" },
            mintToken: { _ in mint.mint() },
            secure: secure ?? HTTPBackedAgentChannel(
                client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
            ),
            sleeper: sleeper,
            now: { mint.now }
        )
        channels.start()
        return Stack(channels: channels, factory: factory, sleeper: sleeper, mint: mint, auth: auth)
    }

    private func token(of connection: FakeWebSocketConnection) -> String? {
        URLComponents(url: connection.url, resolvingAgainstBaseURL: false)?
            .queryItems?.first { $0.name == "token" }?.value
    }

    private func snapshot(_ id: String) -> String {
        #"{"type":"sessions.changed","payload":{"sessions":[{"session_id":"\#(id)","state":"running","created_at":"t"}]}}"#
    }

    func testTheMintedTokenIsReusedUntilItNearlyExpiresOrIsRejected() async throws {
        let stack = makeStack()
        stack.auth.yield(.fullyConnected)
        let hold = stack.channels.acquire("agent-2")
        defer { hold?.release() }

        let first = try await stack.factory.connection(1)
        XCTAssertEqual(first.url.path, "/relay/ws/secure/agent-2/events")
        XCTAssertEqual(token(of: first), stack.mint.issued[0])
        first.emit(.opened)
        first.emit(.text(snapshot("s1")))
        await waitUntil { stack.channels.states["agent-2"]?.synced == true }
        XCTAssertEqual(stack.channels.states["agent-2"]?.sessions.map(\.session_id), ["s1"])

        // A dropped socket reconnects on the cached token, and the list it
        // kept is no longer the agent's word until the next snapshot.
        first.emit(.closed(code: 1006, reason: ""))
        let second = try await stack.factory.connection(2)
        XCTAssertEqual(token(of: second), stack.mint.issued[0])
        second.emit(.opened)
        await waitUntil { stack.channels.states["agent-2"]?.connected == true }
        XCTAssertEqual(stack.channels.states["agent-2"]?.synced, false)

        // Inside the last minute before `exp` the token is minted again.
        stack.mint.advance(by: 3600 - 59)
        second.emit(.closed(code: 1006, reason: ""))
        let third = try await stack.factory.connection(3)
        XCTAssertEqual(token(of: third), stack.mint.issued[1])

        // A refused token is dropped, and a new socket mints a fresh one.
        third.emit(.closed(code: 4001, reason: ""))
        await waitUntil { stack.sleeper.isWaiting }
        stack.sleeper.tick()
        let fourth = try await stack.factory.connection(4)
        XCTAssertEqual(token(of: fourth), stack.mint.issued[2])
        XCTAssertEqual(stack.mint.issued.count, 3)
    }

    /// The Sessions panel can hold a computer that this device has no key for:
    /// its channel opens nothing and plans no retry until the key is there.
    func testAComputerWithoutAccessOpensNoSocketUntilItIsPinned() async throws {
        let identity = UserIdentityStore(keychain: InMemoryKeychainStore())
        identity.saveUserSession(accessToken: "token", email: "user@example.com", userId: "u1", role: "user")
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: identity
        )
        var secure: SecureTransportFactory?
        let stack = makeStack(transports: { sockets in
            let factory = SecureTransportFactory(
                plain: sockets,
                keyring: keyring,
                device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
            )
            secure = factory
            return factory
        })
        stack.auth.yield(.fullyConnected)
        let hold = stack.channels.acquire("agent-2")
        defer { hold?.release() }

        await waitUntil { !stack.mint.issued.isEmpty }
        let openedNothing = await stack.factory.assertNoConnection(beyond: 0)
        XCTAssertTrue(openedNothing)
        XCTAssertFalse(stack.sleeper.isWaiting, "a restart was planned")
        XCTAssertEqual(stack.channels.states["agent-2"]?.connected ?? false, false)

        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
        try keyring.pinAgentKey(X25519KeyPair().publicKey, userId: "u1", agentId: "agent-2", replacing: false)
        try XCTUnwrap(secure).rerouteConnections(agentId: "agent-2")

        let socket = try await stack.factory.connection(1)
        XCTAssertEqual(socket.url.path, "/relay/ws/secure/agent-2/events")
    }

    func testHoldsAreCountedAndTheSocketLingersAfterTheLastRelease() async throws {
        let stack = makeStack()
        stack.auth.yield(.fullyConnected)
        XCTAssertNil(stack.channels.acquire("../agent"), "an id that is not valid opens nothing")
        let first = stack.channels.acquire("agent-2")
        let second = stack.channels.acquire("agent-2")
        let connection = try await stack.factory.connection(1)

        first?.release()
        first?.release()
        XCTAssertEqual(stack.channels.holderCount("agent-2"), 1, "a hold releases once")
        second?.release()
        await waitUntil { stack.sleeper.isWaiting }

        // Reopened within the linger: the same socket serves.
        let third = stack.channels.acquire("agent-2")
        await waitUntil { !stack.sleeper.isWaiting }
        XCTAssertTrue(connection.closeCalls.isEmpty)

        third?.release()
        await waitUntil { stack.sleeper.isWaiting }
        stack.sleeper.tick()
        await waitUntil { !connection.closeCalls.isEmpty }
        XCTAssertFalse(connection.closeCalls.isEmpty)
        XCTAssertNil(stack.channels.states["agent-2"])
        XCTAssertEqual(stack.factory.connections.count, 1)
    }

    /// A socket open when the app was suspended can be dead without knowing
    /// it: a resume gives each held agent a new one and closes a lingering one.
    func testAResumeReopensHeldChannelsAndClosesLingeringOnes() async throws {
        let stack = makeStack()
        stack.auth.yield(.fullyConnected)
        let hold = stack.channels.acquire("agent-2")
        defer { hold?.release() }
        let held = try await stack.factory.connection(1)
        held.emit(.opened)
        held.emit(.text(snapshot("s1")))
        await waitUntil { stack.channels.states["agent-2"]?.synced == true }
        stack.channels.acquire("agent-3")?.release()
        let lingering = try await stack.factory.connection(2)
        await waitUntil { stack.sleeper.isWaiting }

        stack.channels.reconnectAll()

        XCTAssertEqual(stack.channels.states["agent-2"]?.synced, false, "the old list is not the new socket's word")
        XCTAssertNil(stack.channels.states["agent-3"])
        let reopened = try await stack.factory.connection(3)
        XCTAssertEqual(reopened.url.path, "/relay/ws/secure/agent-2/events")
        await waitUntil { !held.closeCalls.isEmpty && !lingering.closeCalls.isEmpty }
        XCTAssertFalse(held.closeCalls.isEmpty)
        XCTAssertFalse(lingering.closeCalls.isEmpty)
        XCTAssertEqual(stack.factory.connections.count, 3)
    }

    func testChannelsCloseOutsideFullyConnectedAndASignOutForgetsTheTokens() async throws {
        let stack = makeStack()
        let hold = stack.channels.acquire("agent-2")
        defer { hold?.release() }
        stack.auth.yield(.fullyConnected)
        let first = try await stack.factory.connection(1)

        // Every agent switch passes through `.userOnly`.
        stack.auth.yield(.userOnly)
        await waitUntil { !first.closeCalls.isEmpty }
        XCTAssertNil(stack.channels.states["agent-2"])
        stack.auth.yield(.fullyConnected)
        let second = try await stack.factory.connection(2)
        XCTAssertEqual(token(of: second), stack.mint.issued[0], "an agent switch keeps the minted tokens")

        stack.auth.yield(.unauthenticated)
        await waitUntil { !second.closeCalls.isEmpty }
        stack.auth.yield(.fullyConnected)
        let third = try await stack.factory.connection(3)
        XCTAssertEqual(token(of: third), stack.mint.issued[1], "the next account never gets them")
    }

    func testAStopOnAnotherAgentUsesItsOwnTokenRenewedOnceAfterA401() async throws {
        let stack = makeStack()
        StubURLProtocol.enqueue(status: 204, body: "")
        StubURLProtocol.enqueue(status: 401, body: #"{"detail":"Invalid token"}"#)
        StubURLProtocol.enqueue(status: 404, body: #"{"detail":"Session not found"}"#)

        try await stack.channels.stopSession(agentId: "agent-2", sessionId: "s8", force: true, removeWorktree: false)
        // The cached token is refused: one fresh mint and one retry, whose 404
        // means the session is already gone.
        try await stack.channels.stopSession(agentId: "agent-2", sessionId: "s9", force: false, removeWorktree: false)

        let requests = StubURLProtocol.requests
        XCTAssertEqual(requests.map(\.httpMethod), ["DELETE", "DELETE", "DELETE"])
        XCTAssertEqual(
            requests.first?.url?.absoluteString,
            "https://relay.example.com/proxy/agent-2/api/sessions/s8?force=true"
        )
        XCTAssertEqual(
            requests.map { $0.value(forHTTPHeaderField: "Authorization") },
            ["Bearer \(stack.mint.issued[0])", "Bearer \(stack.mint.issued[0])", "Bearer \(stack.mint.issued[1])"]
        )
    }
}
