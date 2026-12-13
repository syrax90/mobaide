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
        factory.strictMode.hintsRead([])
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
        factory.strictMode.hintsRead([])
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

    /// PROTOCOL.md "Secure channel strict mode", The list hint: while the
    /// agent list says strict mode, an agent with no pin gets no plaintext
    /// socket at all, not even one each 30 seconds. A pin wins over it.
    func testTheStrictHintOfTheAgentListOpensNoPlaintextSocketUntilItGoes() async throws {
        let clock = TestClock()
        let factory = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") },
            now: { clock.now }
        )
        factory.strictMode.hintsRead([])
        let events = try url("wss://relay.test/relay/ws/events/A1?token=t")
        factory.strictMode.setStrictHints([agent])

        await assertRefused(factory.makeConnection(url: events), "while the hint holds")
        clock.advance(by: .seconds(60))
        await assertRefused(factory.makeConnection(url: events), "a minute later")

        factory.strictMode.setStrictHints([])
        _ = factory.makeConnection(url: events)
        XCTAssertEqual(plain.connections.map(\.url), [events])

        factory.strictMode.setStrictHints([agent])
        try pin(for: user)
        XCTAssertTrue(factory.makeConnection(url: events) is SecureWebSocketConnection)
    }

    /// A factory whose strict-hint timer ends only when the test releases the sleeper.
    private func hintWaitFactory(sleeper: ManualSleeper) -> SecureTransportFactory {
        SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") },
            sleeper: sleeper
        )
    }

    private func firstEvent(of connection: any WebSocketTransportConnection) async -> WebSocketTransportEvent? {
        for await event in connection.events {
            return event
        }
        return nil
    }

    /// PROTOCOL.md "Secure channel strict mode": until the agent list of the
    /// account answered once, a plaintext socket of an agent with no pin opens
    /// nothing. Then the answer decides: a strict hint refuses the socket, no
    /// hint opens it. The wait itself is no refusal.
    func testAPlaintextSocketWaitsForTheFirstAgentListAndTheListDecides() async throws {
        let sleeper = ManualSleeper()
        defer { sleeper.release() }
        let factory = hintWaitFactory(sleeper: sleeper)
        let strict = try url("wss://relay.test/relay/ws/events/A1?token=t")
        let notStrict = try url("wss://relay.test/relay/ws/events/A2?token=t")

        let held = factory.makeConnection(url: strict)
        let waiting = factory.makeConnection(url: notStrict)
        held.start()
        waiting.start()
        XCTAssertFalse(factory.strictMode.hintsKnown)
        XCTAssertTrue(plain.connections.isEmpty)

        factory.strictMode.hintsRead([agent])

        let refused = await firstEvent(of: held)
        guard case .failed = refused else {
            return XCTFail("expected a refused socket, got \(String(describing: refused))")
        }
        let socket = try await plain.connection(1)
        XCTAssertEqual(socket.url, notStrict)
        XCTAssertEqual(plain.connections.count, 1)
    }

    /// With no answer of the agent list, the wait ends after `maxHintWait` on
    /// the gate's own timer: a list that cannot be read keeps no computer closed.
    func testThePlaintextWaitEndsAfterFiveSecondsWithNoAgentList() async throws {
        let sleeper = ManualSleeper()
        let factory = hintWaitFactory(sleeper: sleeper)
        let events = try url("wss://relay.test/relay/ws/events/A1?token=t")
        let waiting = factory.makeConnection(url: events)
        waiting.start()

        sleeper.release()

        let socket = try await plain.connection(1)
        XCTAssertEqual(socket.url, events)
        XCTAssertEqual(sleeper.durations, [StrictModeGate.maxHintWait])
        XCTAssertTrue(factory.strictMode.hintsKnown)
    }

    /// Another account signed in: its plaintext sockets wait again for its own
    /// agent list, and that list decides.
    func testAnotherAccountWaitsAgainForItsAgentList() async throws {
        let sleeper = ManualSleeper()
        defer { sleeper.release() }
        let factory = hintWaitFactory(sleeper: sleeper)
        let events = try url("wss://relay.test/relay/ws/events/A1?token=t")
        factory.strictMode.hintsRead([])

        factory.strictMode.accountChanged()

        XCTAssertFalse(factory.strictMode.hintsKnown)
        let held = factory.makeConnection(url: events)
        held.start()
        guard plain.connections.isEmpty else {
            return XCTFail("a plaintext socket opened before the list of the new account answered")
        }
        factory.strictMode.hintsRead([agent])
        let refused = await firstEvent(of: held)
        guard case .failed = refused else {
            return XCTFail("expected a refused socket, got \(String(describing: refused))")
        }
        XCTAssertTrue(plain.connections.isEmpty)
    }

    /// PROTOCOL.md "The list hint": a hint that goes says that the agent left
    /// strict mode, so its refusal goes too; an agent whose hint did not change
    /// keeps its 30-second wait.
    func testAHintThatGoesEndsTheRefusalOfThatAgentOnly() {
        let gate = StrictModeGate(reporter: nil)
        gate.hintsRead([agent])
        gate.refused(agentId: agent)
        gate.refused(agentId: "A2")

        gate.setStrictHints([])

        XCTAssertTrue(gate.claimAttempt(agentId: agent))
        XCTAssertFalse(gate.claimAttempt(agentId: "A2"))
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
