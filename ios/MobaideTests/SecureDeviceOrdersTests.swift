import XCTest
@testable import Mobaide

/// A test-only agent on one `requests` connection: it answers each request
/// with the status that the test set for its request ID (`503` when none).
private final class AnsweringAgent: @unchecked Sendable {
    let agent = TestSecureAgent()
    private let lock = NSLock()
    private var statuses: [String: Int] = [:]
    private var seenIds: [String] = []
    private var settingsAnswer: [String: Bool] = [:]
    private var uninstallStatus = 200
    private var seenSettings: [[String: Bool]] = []
    private var seenCalls: [String] = []

    /// Each call as `METHOD path`, in the order they came.
    var calls: [String] { lock.withLock { seenCalls } }
    var seen: [String] { lock.withLock { seenIds } }
    /// The bodies of the settings orders, in the order they came.
    var settingsBodies: [[String: Bool]] { lock.withLock { seenSettings } }

    func answer(_ requestId: String, with status: Int) {
        lock.withLock { statuses[requestId] = status }
    }

    /// A settings order gets `200` with this body.
    func answerSettings(_ body: [String: Bool]) {
        lock.withLock { settingsAnswer = body }
    }

    func answerUninstall(with status: Int) {
        lock.withLock { uninstallStatus = status }
    }

    func serve(_ socket: FakeWebSocketConnection, agentId: String) async throws {
        try await agent.serveRequests(on: socket, agentId: agentId) { request in
            let requestId = request["request_id"] as? String ?? ""
            let path = request["path"] as? String ?? ""
            let method = request["method"] as? String ?? ""
            let sentBody = request["body"] as? [String: Bool] ?? [:]
            let (status, body) = lock.withLock { () -> (Int, [String: Bool]) in
                seenIds.append(requestId)
                seenCalls.append("\(method) \(path)")
                if path == SecureDeviceOrders.uninstallPath { return (uninstallStatus, [:]) }
                guard path == SecureDeviceOrders.settingsPath else { return (statuses[requestId] ?? 503, [:]) }
                seenSettings.append(sentBody)
                return (200, settingsAnswer)
            }
            return (status, body)
        }
    }
}

/// The time of the order queue: it moves only when the test moves it.
private final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    // Whole seconds, so that moving it by 30 s gives exactly 30 s.
    private var current = Date(timeIntervalSince1970: Date().timeIntervalSince1970.rounded(.down))

    var now: Date { lock.withLock { current } }
    func advance(by seconds: TimeInterval) { lock.withLock { current += seconds } }
}

/// The order queue of PROTOCOL.md "Secure channel order queue", on the real
/// queue, request router and secure connection: which entries stay after each
/// answer of the agent, and what a full queue does.
final class SecureDeviceOrdersTests: XCTestCase {
    private let user = "u1"
    private let agentId = "A1"
    private let answering = AnsweringAgent()
    private let clock = TestClock()
    private var keyring: SecureChannelKeyring!
    private var userIdentityStore: UserIdentityStore!
    private var plain: FakeWebSocketTransportFactory!
    private var queue: SecureOrderQueue!
    private var orders: SecureDeviceOrders!
    private var agentTask: Task<Void, any Error>?

    override func setUpWithError() throws {
        try super.setUpWithError()
        let session = SessionHarness(userLoggedIn: true)
        userIdentityStore = session.userIdentityStore
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: session.userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        try keyring.pinAgentKey(answering.agent.key.publicKey, userId: user, agentId: agentId, replacing: false)
        self.keyring = keyring
        plain = FakeWebSocketTransportFactory()
        let transports = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
        )
        queue = SecureOrderQueue(keychain: InMemoryKeychainStore())
        let clock = clock
        orders = SecureDeviceOrders(
            keyring: keyring,
            requests: SecureRequestRouter(keyring: keyring, transports: transports),
            queue: queue,
            tokenStore: session.tokenStore,
            agentTokens: FakeAgentTokens(),
            userToken: { "user-token" },
            mintToken: { _, _ in "minted" },
            relayServerURL: { "https://relay.test" },
            now: { clock.now }
        )
    }

    override func tearDown() async throws {
        agentTask?.cancel()
        await orders.forgetTokens()
        try await super.tearDown()
    }

    private func startAgent() {
        let plain = plain!
        let answering = answering
        let agentId = agentId
        agentTask = Task {
            try await answering.serve(try await plain.connection(1, timeout: .seconds(30)), agentId: agentId)
        }
    }

    private func entry(_ requestId: String, agentId: String? = nil) -> SecureQueuedOrder {
        SecureQueuedOrder(
            agent_id: agentId ?? self.agentId,
            path: SecureDeviceOrders.devicesPath,
            body: Data(#"{"device_key":"ab"}"#.utf8),
            request_id: requestId,
            created_at: Date()
        )
    }

    private func queued() throws -> [String] {
        try (queue.entries(userId: user, agentId: agentId) + queue.entries(userId: user, agentId: "A2"))
            .map(\.request_id)
    }

    /// PROTOCOL.md "Secure channel strict mode": the browser choice goes in
    /// the same settings order, and only an answer with both values counts.
    func testStrictModeWithTheBrowserChoiceSendsBothKeysInOneOrderAndNeedsBothInTheAnswer() async throws {
        startAgent()
        answering.answerSettings(["strict_mode": true, "refuse_browsers": true])

        let both = try await orders.turnStrictModeOn(agentId: agentId, refuseBrowsers: true)
        answering.answerSettings(["strict_mode": true])
        let alone = try await orders.turnStrictModeOn(agentId: agentId)
        do {
            _ = try await orders.turnStrictModeOn(agentId: agentId, refuseBrowsers: true)
            XCTFail("an answer without the browser setting must not count as done")
        } catch {}

        XCTAssertEqual(answering.settingsBodies, [
            ["strict_mode": true, "refuse_browsers": true],
            ["strict_mode": true],
            ["strict_mode": true, "refuse_browsers": true],
        ])
        XCTAssertEqual(both.strictMode, true)
        XCTAssertEqual(both.refuseBrowsers, true)
        XCTAssertEqual(alone.strictMode, true)
        XCTAssertNil(alone.refuseBrowsers)
    }

    /// Only a `2xx` of the computer itself is a done uninstall. The order
    /// never waits in the queue: it must not run later.
    func testAnUninstallOrderIsDoneOnlyAfterA2xxAndIsNeverQueued() async throws {
        startAgent()

        try await orders.uninstall(agentId: agentId)
        XCTAssertEqual(answering.calls, ["POST /api/secure/uninstall"])

        for status in [404, 409, 500, 503] {
            answering.answerUninstall(with: status)
            do {
                try await orders.uninstall(agentId: agentId)
                XCTFail("\(status) must not count as done")
            } catch {
                XCTAssertEqual((error as? APIError)?.code, status)
            }
        }
        XCTAssertEqual(answering.calls.count, 5, "one call for each order")
        XCTAssertEqual(try queued(), [])
    }

    func testAnUninstallOrderToAComputerWithoutAPinSendsNothing() async throws {
        do {
            try await orders.uninstall(agentId: "A2")
            XCTFail("an order without a pin must throw")
        } catch {
            XCTAssertEqual(error as? SecureDeviceOrders.CallError, .notSecured)
        }
        XCTAssertTrue(plain.connections.isEmpty)
        XCTAssertEqual(try queued(), [])
    }

    func testAnEntryGoesAfter2xx400403404Or409AndStaysAfterAnyOtherAnswer() async throws {
        startAgent()
        let ends = [200, 201, 400, 403, 404, 409]
        let keeps = [401, 405, 408, 422, 429, 500, 503, 504]

        for status in ends + keeps {
            let requestId = "r-\(status)"
            try queue.append(entry(requestId), userId: user)
            answering.answer(requestId, with: status)

            _ = await orders.flush(agentId: agentId)

            let left = try queued()
            XCTAssertEqual(left, ends.contains(status) ? [] : [requestId], "\(status)")
            try queue.remove(requestId: requestId, userId: user)
        }
    }

    func testTheEntriesOfOneAgentGoOutInOrderAndTheFirstThatStaysStopsTheRest() async throws {
        startAgent()
        for order in [entry("r-1"), entry("r-2"), entry("r-3"), entry("r-4", agentId: "A2")] {
            try queue.append(order, userId: user)
        }
        answering.answer("r-1", with: 409)
        answering.answer("r-2", with: 503)

        _ = await orders.flush(agentId: agentId)
        let afterFirstRun = try queued()
        answering.answer("r-2", with: 201)
        answering.answer("r-3", with: 201)
        _ = await orders.flush(agentId: agentId)

        XCTAssertEqual(afterFirstRun, ["r-2", "r-3", "r-4"])
        XCTAssertEqual(answering.seen, ["r-1", "r-2", "r-2", "r-3"])
        XCTAssertEqual(try queued(), ["r-4"])
    }

    func testAnEntryStaysAfterAnAnswerThatThisAppMadeAndGoesAfterA403FromTheAgent() async throws {
        let body = Data(#"{"device_id":"0f8fad5b-d9cb-469f-a165-70867728950e","ordered_at":1700000000}"#.utf8)
        try queue.append(
            SecureQueuedOrder(
                agent_id: agentId, path: SecureDeviceOrders.removePath, body: body,
                request_id: "r-1", created_at: Date()
            ),
            userId: user
        )
        answering.answer("r-1", with: 403)
        let plain = plain!
        // The relay ends the first connection with 4003 before the agent saw a request.
        let relay = Task {
            let first = try await plain.connection(1)
            first.emit(.opened)
            first.emit(.closed(code: 4003, reason: ""))
        }

        _ = await orders.flush(agentId: agentId)
        try await relay.value
        let afterTheClose = try queued()
        let answering = answering
        let agentId = agentId
        agentTask = Task {
            try await answering.serve(try await plain.connection(2, timeout: .seconds(30)), agentId: agentId)
        }
        _ = await orders.flush(agentId: agentId)

        XCTAssertEqual(afterTheClose, ["r-1"])
        XCTAssertEqual(answering.seen, ["r-1"])
        XCTAssertEqual(try queued(), [])
    }

    /// The agent list can show an agent online for a long time: `flushOnline`
    /// starts no pass while one runs, and none until 30 s after the last one
    /// ended. Each explicit `flush` waits for every pass started before it.
    func testFlushOnlineStartsNoPassWhileOneRunsAndSendsAgain30SecondsAfterTheLast() async throws {
        try queue.append(entry("r-1"), userId: user)
        let online = [
            AgentSummaryResponse(
                agent_id: agentId, name: "Desk", online: true, created_at: "2026-01-01T00:00:00Z", last_seen_at: nil
            ),
        ]

        await orders.flushOnline(online)
        // The first pass runs: its connection waits for the agent.
        let socket = try await plain.connection(1)
        await orders.flushOnline(online)
        let answering = answering
        let agentId = agentId
        agentTask = Task { try await answering.serve(socket, agentId: agentId) }
        _ = await orders.flush(agentId: agentId)
        let whileAPassRan = answering.seen.count
        clock.advance(by: SecureDeviceOrders.retryAfter - 1)
        await orders.flushOnline(online)
        _ = await orders.flush(agentId: agentId)
        let tooSoon = answering.seen.count
        clock.advance(by: SecureDeviceOrders.retryAfter)
        await orders.flushOnline(online)
        _ = await orders.flush(agentId: agentId)

        XCTAssertEqual(whileAPassRan, 2, "the first pass and the explicit flush")
        XCTAssertEqual(tooSoon, 3, "only the explicit flush")
        XCTAssertEqual(answering.seen.count, 5, "the pass 30 s later and the explicit flush")
        XCTAssertEqual(try queued(), ["r-1"])
    }

    func testAFullQueueKeepsNoNewOrderAndDropsNoOldOne() async throws {
        let body = Data(#"{"device_id":"0f8fad5b-d9cb-469f-a165-70867728950e"}"#.utf8)

        let waiting = await orders.order(agentId: agentId, path: SecureDeviceOrders.removePath, body: body, online: false)
        for index in 1..<SecureOrderQueue.maxEntries {
            try queue.append(entry("old-\(index)"), userId: user)
        }
        let before = try queued()
        let refused = await orders.order(agentId: agentId, path: SecureDeviceOrders.removePath, body: body, online: false)

        XCTAssertEqual(waiting, .queued)
        XCTAssertEqual(refused, .queueFull)
        XCTAssertEqual(before.count, SecureOrderQueue.maxEntries)
        XCTAssertEqual(try queued(), before)
        XCTAssertTrue(plain.connections.isEmpty, "an order went out to an offline agent")
    }

    /// PROTOCOL.md "Secure channel device management", Capability: a computer
    /// whose list entry takes no device orders gets none, now or from the
    /// queue. A computer with no list entry still gets one.
    func testAComputerThatTakesNoDeviceOrdersGetsNoneAndAnUnlistedOneStillGetsOne() async throws {
        startAgent()
        let deviceId = "6ba7b810-9dad-11d1-80b4-00c04fd430c8"
        let outdated = [
            AgentSummaryResponse(
                agent_id: agentId, name: "Desk", online: true, created_at: "2026-01-01T00:00:00Z",
                last_seen_at: nil, supports_device_orders: false
            ),
        ]

        let refused = await orders.removeEverywhere(deviceId: deviceId, agents: outdated, orderedAt: clock.now)
        let afterTheRefusal = try queued()
        let unlisted = await orders.removeEverywhere(deviceId: deviceId, agents: [], orderedAt: clock.now)

        XCTAssertEqual(refused, [SecureDeviceOrders.AgentOrderResult(agentId: agentId, outcome: .agentOutdated)])
        XCTAssertEqual(afterTheRefusal, [])
        XCTAssertEqual(answering.seen, [])
        XCTAssertEqual(unlisted, [SecureDeviceOrders.AgentOrderResult(agentId: agentId, outcome: .queued)])
        XCTAssertEqual(try queued().count, 1)
    }

    /// PROTOCOL.md "Secure channel device approval", approving device: a
    /// waiting add order to a computer that removed this device would never
    /// arrive, so the new device must not pin that computer's key.
    func testAComputerThatRemovedThisDeviceIsNotApprovedAndStaysOutOfTheSealedValue() async throws {
        let laptopKey = X25519KeyPair().publicKey
        try keyring.pinAgentKey(laptopKey, userId: user, agentId: "A2", replacing: false)
        StubURLProtocol.reset()
        StubURLProtocol.enqueue(status: 204, body: "")
        let secret = Data((0..<UInt8(DeviceLink.secretLength)).map { $0 })
        let newDeviceKey = X25519KeyPair().publicKey
        let code = ApprovalCode(
            linkId: String(repeating: "c", count: 32),
            expUnix: Int64(Date().timeIntervalSince1970) + 600,
            deviceKey: DeviceLink.hex(newDeviceKey),
            linkSecret: DeviceLink.hex(secret),
            deviceId: "6ba7b810-9dad-11d1-80b4-00c04fd430c8",
            platform: "android",
            name: "Pixel"
        )
        let removedHere = agentId
        let approval = SecureDeviceApproval(
            keyring: keyring,
            orders: orders,
            centralAPI: CentralAPI(
                centralServerURL: "https://relay.test",
                sessionInvalidator: FakeSessionInvalidator(),
                client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
            ),
            userIdentityStore: userIdentityStore,
            deviceName: { "iPhone" },
            loadAgents: {
                [
                    AgentSummaryResponse(
                        agent_id: removedHere, name: "Desk", online: false, created_at: "2026-01-01T00:00:00Z",
                        last_seen_at: nil, supports_device_orders: true
                    ),
                    AgentSummaryResponse(
                        agent_id: "A2", name: "Laptop", online: false, created_at: "2026-01-01T00:00:00Z",
                        last_seen_at: nil, supports_device_orders: true
                    ),
                ]
            },
            secureState: { agent in
                agent.agent_id == removedHere ? .deviceRemoved(fingerprint: "fp") : .encrypted(fingerprint: "fp")
            }
        )

        let outcome = await approval.approve(code)
        let request = try WireJSON.decoder().decode(
            DeviceLinkSealRequest.self, from: try XCTUnwrap(StubURLProtocol.bodies.first)
        )
        let linked = try DeviceLink.open(request.sealed, secret: secret, linkId: code.linkId, deviceKey: newDeviceKey)

        XCTAssertEqual(outcome, .done([
            SecureDeviceApproval.ComputerResult(agentId: removedHere, name: "Desk", outcome: .refused(.notEnrolledHere)),
            SecureDeviceApproval.ComputerResult(agentId: "A2", name: "Laptop", outcome: .waiting),
        ]))
        XCTAssertEqual(linked.agents, [
            LinkedAgents.Agent(agentId: "A2", agentKey: DeviceLink.hex(laptopKey), order: .queued),
        ])
    }
}
