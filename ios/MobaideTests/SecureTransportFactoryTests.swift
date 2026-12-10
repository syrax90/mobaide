import XCTest
@testable import Mobaide

/// The time of the strict-mode wait: it moves only when the test moves it.
private final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private let start = ContinuousClock.now
    private var offset = Duration.zero

    var now: ContinuousClock.Instant { lock.withLock { start.advanced(by: offset) } }
    func advance(by duration: Duration) { lock.withLock { offset += duration } }
}

/// `SecureTransportFactory` is the one place where the app opens a WebSocket
/// to an agent. A pinned agent gets the secure route only, an agent that no
/// account on this device pinned gets its plaintext socket unchanged, and
/// every other case opens nothing. "Nothing" must never become plaintext.
final class SecureTransportFactoryTests: XCTestCase {
    private let user = "user-1"
    private let agent = "A1"
    private var identity: UserIdentityStore!
    private var keyring: SecureChannelKeyring!
    private var plain: FakeWebSocketTransportFactory!
    private var factory: SecureTransportFactory!

    override func setUp() {
        super.setUp()
        identity = UserIdentityStore(keychain: InMemoryKeychainStore())
        identity.saveUserSession(accessToken: "token", email: "user@test.local", userId: user, role: "viewer")
        keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: identity
        )
        plain = FakeWebSocketTransportFactory()
        factory = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
        )
    }

    private func url(_ string: String) throws -> URL {
        try XCTUnwrap(URL(string: string))
    }

    private func pin(for userId: String) throws {
        XCTAssertTrue(keyring.ensureDeviceKey(userId: userId))
        try keyring.pinAgentKey(X25519KeyPair().publicKey, userId: userId, agentId: agent, replacing: false)
    }

    /// A refused connection fails at once, so the owner's reconnect logic asks the factory again.
    private func assertRefused(
        _ connection: any WebSocketTransportConnection, _ message: String,
        file: StaticString = #filePath, line: UInt = #line
    ) async {
        XCTAssertTrue(plain.connections.isEmpty, "\(message): a socket was opened", file: file, line: line)
        connection.start()
        var first: WebSocketTransportEvent?
        for await event in connection.events {
            first = event
            break
        }
        guard case .failed = first else {
            return XCTFail("\(message): expected a failed connection, got \(String(describing: first))", file: file, line: line)
        }
    }

    func testAnAgentThatNoAccountPinnedGetsItsPlaintextSocketUnchanged() throws {
        let events = try url("wss://relay.test/relay/ws/events/A1?token=t")
        let own = try url("wss://relay.test/ws/user-events?token=t")

        _ = factory.makeConnection(url: events)
        _ = factory.makeConnection(url: own)

        XCTAssertEqual(plain.connections.map(\.url), [events, own])
    }

    func testAPinnedAgentOpensOnlyTheSecureRoute() throws {
        try pin(for: user)

        let session = factory.makeConnection(url: try url("wss://relay.test/relay/ws/session/A1/s-1?token=t"))
        let requests = factory.makeRequestsConnection(agentId: agent, relayServerURL: "https://relay.test", token: "t")

        XCTAssertTrue(session is SecureWebSocketConnection)
        XCTAssertNotNil(requests)
        XCTAssertEqual(
            plain.connections.map(\.url.absoluteString),
            [
                "wss://relay.test/relay/ws/secure/A1/session_io?token=t&session_id=s-1",
                "wss://relay.test/relay/ws/secure/A1/requests?token=t",
            ]
        )
    }

    func testAPinOfAnotherAccountOnThisDeviceOpensNoSocket() async throws {
        try pin(for: "user-2")

        let connection = factory.makeConnection(url: try url("wss://relay.test/relay/ws/events/A1?token=t"))

        await assertRefused(connection, "another account's pin")
        XCTAssertNil(factory.makeRequestsConnection(agentId: agent, relayServerURL: "https://relay.test", token: "t"))
        XCTAssertTrue(plain.connections.isEmpty)
    }

    func testNoAccountOrAnEnrolmentInProgressOpensNoSocket() async throws {
        let events = try url("wss://relay.test/relay/ws/events/A1?token=t")

        keyring.beginEnrolment(agentId: agent)
        await assertRefused(factory.makeConnection(url: events), "enrolment in progress")
        keyring.endEnrolment(agentId: agent)

        identity.saveUserSession(accessToken: "token", email: "user@test.local", userId: "user 1", role: "viewer")
        await assertRefused(factory.makeConnection(url: events), "user ID that is not valid")

        identity.clearUserSession()
        await assertRefused(factory.makeConnection(url: events), "signed out")
    }

    func testAURLThatIsNotAKnownRouteOpensNoSocketAlsoWithNoPin() async throws {
        for string in [
            "wss://relay.test/relay/ws/events/bad%2Fid?token=t",
            "wss://relay.test/relay/ws/events/bad%20id?token=t",
            "wss://relay.test/relay/ws/session/A1/s%2F1?token=t",
            "wss://relay.test/relay/ws/terminal/A1?token=t",
            "wss://relay.test/ws/other?token=t",
        ] {
            await assertRefused(factory.makeConnection(url: try url(string)), string)
        }
        XCTAssertNil(factory.makeRequestsConnection(agentId: "a/b", relayServerURL: "https://relay.test", token: "t"))
        XCTAssertTrue(plain.connections.isEmpty)
    }

    func testARequestsConnectionExistsOnlyForAPinnedAgent() {
        XCTAssertNil(factory.makeRequestsConnection(agentId: agent, relayServerURL: "https://relay.test", token: "t"))
        XCTAssertTrue(plain.connections.isEmpty)
    }

    /// PROTOCOL.md "Secure channel strict mode", Clients: after the relay
    /// closes a plaintext socket with `4026`, this device opens one plaintext
    /// socket to that agent each 30 seconds. Data on a plaintext socket ends
    /// the wait.
    func testAStrictAgentGetsOnePlaintextSocketEach30SecondsUntilItServesPlaintext() async throws {
        let clock = TestClock()
        let factory = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") },
            now: { clock.now }
        )
        let events = try url("wss://relay.test/relay/ws/events/A1?token=t")

        let first = factory.makeConnection(url: events)
        first.start()
        try XCTUnwrap(plain.connections.first).emit(
            .closed(code: SecureChannelCloseCode.secureChannelRequired, reason: "secure_channel_required")
        )
        for await event in first.events {
            if case .closed = event { break }
        }

        clock.advance(by: .seconds(29))
        let held = factory.makeConnection(url: events)
        XCTAssertEqual(plain.connections.count, 1)
        held.start()
        var firstHeld: WebSocketTransportEvent?
        for await event in held.events {
            firstHeld = event
            break
        }
        guard case .failed = firstHeld else {
            return XCTFail("expected a failed connection, got \(String(describing: firstHeld))")
        }

        clock.advance(by: .seconds(1))
        let retry = factory.makeConnection(url: events)
        _ = factory.makeConnection(url: events)
        // The window has one try only.
        XCTAssertEqual(plain.connections.count, 2)

        retry.start()
        plain.connections[1].emit(.text("{}"))
        for await event in retry.events {
            if case .text = event { break }
        }
        _ = factory.makeConnection(url: events)

        XCTAssertEqual(plain.connections.count, 3)
    }

    /// Sign-out ends every wait: the next account starts with no held agent.
    func testSignOutEndsTheStrictModeWait() {
        let gate = StrictModeGate(reporter: nil)
        gate.refused(agentId: agent)
        XCTAssertFalse(gate.claimAttempt(agentId: agent))

        gate.forgetAll()

        XCTAssertTrue(gate.claimAttempt(agentId: agent))
    }
}
