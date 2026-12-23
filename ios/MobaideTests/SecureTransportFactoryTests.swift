import XCTest
@testable import Mobaide

/// A keychain that runs `afterRead` one time, after it read one item and
/// before the caller gets the old value.
private final class InterruptedKeychainStore: KeychainStoring, @unchecked Sendable {
    let accessibility = KeychainAccessibility.afterFirstUnlockThisDeviceOnly
    private let items = InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly)
    private let lock = NSLock()
    private var pending: (key: String, run: () -> Void)?

    func afterRead(of key: String, _ run: @escaping () -> Void) {
        lock.withLock { pending = (key, run) }
    }

    func read(forKey key: String) -> KeychainReadResult {
        let result = items.read(forKey: key)
        let run = lock.withLock { () -> (() -> Void)? in
            guard let pending, pending.key == key else { return nil }
            self.pending = nil
            return pending.run
        }
        run?()
        return result
    }

    func data(forKey key: String) -> Data? { items.data(forKey: key) }
    func set(_ data: Data, forKey key: String) { items.set(data, forKey: key) }
    func removeValue(forKey key: String) { items.removeValue(forKey: key) }
    func removeAll() { items.removeAll() }
    func add(_ data: Data, forKey key: String) -> Bool { items.add(data, forKey: key) }
    func update(_ data: Data, forKey key: String) -> Bool { items.update(data, forKey: key) }
}

/// `SecureTransportFactory` is the one place where the app opens a WebSocket
/// to an agent. A pinned agent gets the secure route only, and every other
/// case opens nothing.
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

    private func agentURL(_ purpose: SecureChannelWire.Purpose, sessionId: String = "") throws -> URL {
        try url(try XCTUnwrap(RelayRouting.agentWebSocketURLString(
            relayServerURL: "https://relay.test",
            channel: .init(agentId: agent, purpose: purpose, sessionId: sessionId),
            token: "t"
        )))
    }

    /// The realtime channels of the app: a terminal or a chat, the sessions
    /// list, the event bus and Auto Scan.
    private func realtimeURLs() throws -> [URL] {
        [
            try agentURL(.sessionIO, sessionId: "s-1"),
            try agentURL(.sessionsList),
            try agentURL(.events),
            try agentURL(.autoscan),
        ]
    }

    /// A waiting connection opens no socket and gives its owner no event, so
    /// no reconnect loop starts. After `end` it ends as rerouted, and that is
    /// its first event.
    private func assertWaits(
        _ connections: [any WebSocketTransportConnection], until end: () throws -> Void,
        file: StaticString = #filePath, line: UInt = #line
    ) async throws {
        connections.forEach { $0.start() }
        try await Task.sleep(for: .milliseconds(20))
        XCTAssertTrue(plain.connections.isEmpty, "a socket was opened", file: file, line: line)
        try end()
        for connection in connections {
            var first: WebSocketTransportEvent?
            for await event in connection.events {
                first = event
                break
            }
            guard case .closed(let code, _) = first, code == SecureChannelCloseCode.rerouted else {
                return XCTFail("expected a rerouted connection, got \(String(describing: first))", file: file, line: line)
            }
        }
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

    func testTheOwnChannelOfTheRelayGetsItsSocketUnchanged() throws {
        let own = try url("wss://relay.test/ws/user-events?token=t")

        _ = factory.makeConnection(url: own)

        XCTAssertEqual(plain.connections.map(\.url), [own])
    }

    func testAPinnedAgentOpensOnlyTheSecureRoute() throws {
        try pin(for: user)

        let realtime = try realtimeURLs().map(factory.makeConnection(url:))
        let requests = factory.makeRequestsConnection(agentId: agent, relayServerURL: "https://relay.test", token: "t")

        XCTAssertTrue(realtime.allSatisfy { $0 is SecureWebSocketConnection })
        XCTAssertNotNil(requests)
        XCTAssertEqual(
            plain.connections.map(\.url.absoluteString),
            [
                "wss://relay.test/relay/ws/secure/A1/session_io?token=t&session_id=s-1",
                "wss://relay.test/relay/ws/secure/A1/sessions_list?token=t",
                "wss://relay.test/relay/ws/secure/A1/events?token=t",
                "wss://relay.test/relay/ws/secure/A1/autoscan?token=t",
                "wss://relay.test/relay/ws/secure/A1/requests?token=t",
            ]
        )
    }

    /// With no pin, a realtime connection opens nothing and only waits. The
    /// pin reroutes it, and the next connection of its owner is secure.
    func testWithoutAPinEachRealtimeConnectionWaitsAndIsReroutedAfterThePin() async throws {
        let waiting = try realtimeURLs().map(factory.makeConnection(url:))

        try await assertWaits(waiting) {
            try pin(for: user)
            factory.rerouteConnections(agentId: agent)
        }

        XCTAssertTrue(plain.connections.isEmpty)
        let next = factory.makeConnection(url: try agentURL(.events))
        XCTAssertTrue(next is SecureWebSocketConnection)
        XCTAssertEqual(plain.connections.map(\.url), [try agentURL(.events)])
    }

    func testAPinOfAnotherAccountOnThisDeviceOpensNoSocketAndTheConnectionWaits() async throws {
        try pin(for: "user-2")
        let waiting = try realtimeURLs().map(factory.makeConnection(url:))

        try await assertWaits(waiting) {
            factory.rerouteConnections(agentId: agent)
        }

        XCTAssertNil(factory.makeRequestsConnection(agentId: agent, relayServerURL: "https://relay.test", token: "t"))
        XCTAssertTrue(plain.connections.isEmpty)
    }

    /// The pin and its reroute come while the factory decides: the reroute
    /// finds no connection yet, and the new one must not wait for ever.
    func testAPinThatComesDuringTheDecisionReroutesTheNewConnection() async throws {
        let keychain = InterruptedKeychainStore()
        let keyring = SecureChannelKeyring(keychain: keychain, userIdentityStore: identity)
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        let factory = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
        )
        keychain.afterRead(of: SecureChannelKeyring.pinOwnersItem) { [user, agent] in
            try? keyring.pinAgentKey(X25519KeyPair().publicKey, userId: user, agentId: agent, replacing: false)
            factory.rerouteConnections(agentId: agent)
        }

        let connection = factory.makeConnection(url: try agentURL(.events))

        XCTAssertNotNil(try keyring.pinnedAgentKey(userId: user, agentId: agent))
        XCTAssertTrue(plain.connections.isEmpty)
        let first = Task { () -> WebSocketTransportEvent? in
            for await event in connection.events { return event }
            return nil
        }
        let limit = Task {
            try await Task.sleep(for: .seconds(5))
            connection.cancel()
        }
        connection.start()
        let event = await first.value
        limit.cancel()
        guard case .closed(let code, _) = event, code == SecureChannelCloseCode.rerouted else {
            return XCTFail("the connection waits although the pin is there: \(String(describing: event))")
        }
        XCTAssertTrue(factory.makeConnection(url: try agentURL(.events)) is SecureWebSocketConnection)
    }

    func testARerouteOfAnotherAgentLeavesTheConnectionWaiting() async throws {
        let waiting = factory.makeConnection(url: try agentURL(.events))

        factory.rerouteConnections(agentId: "A2")

        try await assertWaits([waiting]) {
            factory.rerouteConnections(agentId: agent)
        }
    }

    func testNoAccountOrAnEnrolmentInProgressOpensNoSocket() async throws {
        let events = try agentURL(.events)

        keyring.beginEnrolment(agentId: agent)
        await assertRefused(factory.makeConnection(url: events), "enrolment in progress")
        keyring.endEnrolment(agentId: agent)

        identity.saveUserSession(accessToken: "token", email: "user@test.local", userId: "user 1", role: "viewer")
        await assertRefused(factory.makeConnection(url: events), "user ID that is not valid")

        identity.clearUserSession()
        await assertRefused(factory.makeConnection(url: events), "signed out")
    }

    /// The plaintext routes of an agent are no known routes: with a pin and
    /// with no pin they open nothing.
    func testAURLThatIsNotAKnownRouteOpensNoSocket() async throws {
        let unknown = [
            "wss://relay.test/relay/ws/session/A1/s-1?token=t",
            "wss://relay.test/relay/ws/sessions/A1?token=t",
            "wss://relay.test/relay/ws/events/A1?token=t",
            "wss://relay.test/relay/ws/autoscan/A1?token=t",
            "wss://relay.test/ws/events?token=t",
            "wss://relay.test/relay/ws/secure/bad%2Fid/events?token=t",
            "wss://relay.test/relay/ws/secure/bad%20id/events?token=t",
            "wss://relay.test/relay/ws/secure/A1/session_io?token=t&session_id=s%2F1",
            "wss://relay.test/relay/ws/secure/A1/terminal?token=t",
            "wss://relay.test/ws/other?token=t",
        ]
        for string in unknown {
            await assertRefused(factory.makeConnection(url: try url(string)), "no pin, \(string)")
        }
        try pin(for: user)
        for string in unknown {
            await assertRefused(factory.makeConnection(url: try url(string)), "pinned, \(string)")
        }
        XCTAssertNil(factory.makeRequestsConnection(agentId: "a/b", relayServerURL: "https://relay.test", token: "t"))
        XCTAssertTrue(plain.connections.isEmpty)
    }

    func testARequestsConnectionExistsOnlyForAPinnedAgent() {
        XCTAssertNil(factory.makeRequestsConnection(agentId: agent, relayServerURL: "https://relay.test", token: "t"))
        XCTAssertTrue(plain.connections.isEmpty)
    }
}
