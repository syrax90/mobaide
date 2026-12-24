import XCTest
@testable import Mobaide

/// Counts how often a socket owner asks for a connection, so a retry loop
/// shows even when no socket opens.
private final class CountingTransportFactory: WebSocketTransportFactory, @unchecked Sendable {
    private let inner: any WebSocketTransportFactory
    private let lock = NSLock()
    private var askedCount = 0

    init(_ inner: any WebSocketTransportFactory) {
        self.inner = inner
    }

    var asked: Int { lock.withLock { askedCount } }

    func makeConnection(url: URL) -> any WebSocketTransportConnection {
        lock.withLock { askedCount += 1 }
        return inner.makeConnection(url: url)
    }
}

/// The socket owners of the app on a device without the key of the computer:
/// each one opens nothing and does not retry, and connects over the secure
/// route when the device gets access, without a restart of the app.
@MainActor
final class SecureAccessWaitTests: XCTestCase {
    private var harness: SessionHarness!
    private var keyring: SecureChannelKeyring!
    private var sockets: FakeWebSocketTransportFactory!
    private var secure: SecureTransportFactory!
    private var transports: CountingTransportFactory!
    private var sleeper: RecordingSleeper!

    override func setUp() async throws {
        try await super.setUp()
        harness = SessionHarness(userLoggedIn: true, agentConnected: true)
        keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: harness.userIdentityStore
        )
        sockets = FakeWebSocketTransportFactory()
        secure = SecureTransportFactory(
            plain: sockets,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
        )
        transports = CountingTransportFactory(secure)
        sleeper = RecordingSleeper()
    }

    private var webSocketFactory: WebSocketCoreFactory {
        .live(transportFactory: transports, sleeper: sleeper)
    }

    private func assertWaitsForAccess(
        thenOpens path: String, file: StaticString = #filePath, line: UInt = #line
    ) async throws {
        await waitUntil { self.transports.asked > 0 }
        let openedNothing = await sockets.assertNoConnection(beyond: 0)
        XCTAssertTrue(openedNothing, "a socket was opened without the key", file: file, line: line)
        XCTAssertEqual(transports.asked, 1, "the owner retried", file: file, line: line)
        XCTAssertEqual(sleeper.durations, [], "a retry was planned", file: file, line: line)

        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"), file: file, line: line)
        try keyring.pinAgentKey(X25519KeyPair().publicKey, userId: "u1", agentId: "agent-1", replacing: false)
        secure.rerouteConnections(agentId: "agent-1")

        let socket = try await sockets.connection(1)
        XCTAssertEqual(socket.url.scheme, "wss", file: file, line: line)
        XCTAssertEqual(socket.url.host, "relay.example.com", file: file, line: line)
        XCTAssertEqual(socket.url.path, path, file: file, line: line)
        XCTAssertEqual(sockets.connections.count, 1, file: file, line: line)
    }

    func testTheEventsOfTheSessionsAndWorkspacesLists() async throws {
        let bus = AgentEventBus(
            webSocketFactory: webSocketFactory,
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore
        )
        await bus.start()

        try await assertWaitsForAccess(thenOpens: "/relay/ws/secure/agent-1/events")
    }

    func testATerminal() async throws {
        let model = TerminalTestSupport.model(transportFactory: transports, sleeper: sleeper, harness: harness)
        defer { model.disconnect() }
        model.start()

        try await assertWaitsForAccess(thenOpens: "/relay/ws/secure/agent-1/session_io")
    }

    func testAChat() async throws {
        let tracker = ForegroundSessionTracker()
        let model = ChatSessionModel(
            sessionId: "chat-1",
            webSocketFactory: webSocketFactory,
            sessionManager: harness.sessionManager,
            tokenStore: harness.tokenStore,
            foregroundSessionTracker: tracker,
            reviewPrompt: TerminalTestSupport.reviewPrompt(
                preferencesStore: TerminalTestSupport.isolatedPreferencesStore(),
                foregroundSessionTracker: tracker
            )
        )
        defer { model.disconnect() }
        model.markVisible()

        try await assertWaitsForAccess(thenOpens: "/relay/ws/secure/agent-1/session_io")
    }

    /// A removed device keeps its pin, so its sockets are refused and wait
    /// longer after each attempt. When the computer takes the device again,
    /// each one connects at once and one time only.
    func testTheSocketsOfARemovedDeviceDoNotWaitOutTheirBackoff() async throws {
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
        for agentId in ["agent-1", "agent-2"] {
            try keyring.pinAgentKey(X25519KeyPair().publicKey, userId: "u1", agentId: agentId, replacing: false)
        }
        let backoff = ManualSleeper()
        let cores = WebSocketCores()
        let factory = WebSocketCoreFactory.live(transportFactory: sockets, sleeper: backoff, cores: cores)
        let status = SecureChannelStatus(keyring: keyring, isAgentOnline: { _ in true })
        status.onAccess = { cores.retryNow(agentId: $0) }
        let reporter = SecureChannelReporter()
        status.start(reports: reporter.reports, authStates: AsyncStream.makeStream(of: AuthState.self).stream)
        status.refresh()

        let purposes = [("agent-1", SecureChannelWire.Purpose.events), ("agent-1", .autoscan), ("agent-2", .events)]
        var open: [WebSocketCore] = []
        for (agentId, purpose) in purposes {
            let url = RelayRouting.agentWebSocketURLString(
                relayServerURL: "https://relay.example.com", channel: .init(agentId: agentId, purpose: purpose), token: "t"
            )
            let core = factory.make({ url }, { true })
            open.append(core)
            await core.connect()
            let socket = try await sockets.connection(open.count)
            socket.emit(.closed(code: SecureChannelCloseCode.deviceNotEnrolled, reason: ""))
        }
        await waitUntil { backoff.durations.count == 3 }
        reporter.report(.refused(agentId: "agent-1", .deviceNotEnrolled))
        await waitUntil { status.isBlocked("agent-1") }

        status.pinChanged(agentId: "agent-1")

        _ = try await sockets.connection(5)
        XCTAssertEqual(
            sockets.connections.dropFirst(3).map(\.url.path).sorted(),
            ["/relay/ws/secure/agent-1/autoscan", "/relay/ws/secure/agent-1/events"],
            "only the sockets of that computer connect"
        )
        // A second signal while they connect, as from the first one that opens.
        cores.retryNow(agentId: "agent-1")
        let once = await sockets.assertNoConnection(beyond: 5)
        XCTAssertTrue(once, "a socket was opened twice")
        for core in open {
            await core.disconnect()
        }
    }

    func testAutoScan() async throws {
        let client = AutoScanWsClient(
            webSocketFactory: webSocketFactory,
            urlProvider: AutoScanWsClient.liveURLProvider(
                tokenStore: harness.tokenStore, sessionManager: harness.sessionManager
            ),
            isAuthenticated: AutoScanWsClient.liveIsAuthenticated(sessionManager: harness.sessionManager)
        )
        let frames = client.connect(subscribe: [])
        defer { withExtendedLifetime(frames) {} }

        try await assertWaitsForAccess(thenOpens: "/relay/ws/secure/agent-1/autoscan")
    }
}
