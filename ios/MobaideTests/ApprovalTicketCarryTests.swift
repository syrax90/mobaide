import XCTest
@testable import Mobaide

/// The time of the key ring: it moves only when the test moves it.
private final class TestClock: @unchecked Sendable {
    private let lock = NSLock()
    private var current = Date(timeIntervalSince1970: 1_800_000_000)

    var now: Date { lock.withLock { current } }
    func advance(by seconds: TimeInterval) { lock.withLock { current += seconds } }
}

/// What the owner of one connection saw of it.
private final class EventLog: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: [WebSocketTransportEvent] = []

    func append(_ event: WebSocketTransportEvent) { lock.withLock { stored.append(event) } }

    /// The connection opened or ended: the open result, or the close, was read.
    var settled: Bool {
        lock.withLock {
            stored.contains { event in
                switch event {
                case .opened, .closed, .failed: true
                default: false
                }
            }
        }
    }
}

/// The agents whose online state a status asked for. A failed handshake of
/// a marker asks for it and changes nothing else, so a marker that is here was
/// applied, with every report before it.
@MainActor
private final class AppliedMarkers {
    private(set) var seen: Set<String> = []

    func isOnline(_ agentId: String) -> Bool {
        guard agentId.hasPrefix("marker-") else { return true }
        seen.insert(agentId)
        return false
    }
}

private struct WaitTimeout: Error {
    let what: String
}

/// The new device's side of an approval ticket (PROTOCOL.md, "Secure channel
/// approval ticket", "New device"), on the real key ring, transport factory
/// and secure connection, with a test-only agent as the responder: which
/// connection carries the ticket, and what ends it.
@MainActor
final class ApprovalTicketCarryTests: XCTestCase {
    /// How one `requests` connection ends after its open request.
    private enum End {
        case result(String)
        case closed(UInt16)
    }

    private struct Carrier {
        let socket: FakeWebSocketConnection
        let channel: SecureChannel
        let request: [String: String]
        let log: EventLog
    }

    private let user = "u1"
    private let agentId = "A1"
    private let deviceId = "0f8fad5b-d9cb-469f-a165-70867728950e"
    private let agent = TestSecureAgent()
    private let clock = TestClock()
    private var session: SessionHarness!
    private var keychain: InMemoryKeychainStore!
    private var keyring: SecureChannelKeyring!
    private var plain: FakeWebSocketTransportFactory!
    private var reporter: SecureChannelReporter!
    private var transports: SecureTransportFactory!
    private var requests: SecureRequestRouter!
    private var queue: SecureOrderQueue!
    private var orders: SecureDeviceOrders!
    private var status: SecureChannelStatus!
    private var authStates: AsyncStream<AuthState>.Continuation?
    private var restartedAuthStates: [AsyncStream<AuthState>.Continuation] = []
    private var connections: [SecureWebSocketConnection] = []
    private var collectors: [Task<Void, Never>] = []
    private var markers = 0
    private let applied = AppliedMarkers()

    override func setUp() async throws {
        try await super.setUp()
        let session = SessionHarness(userLoggedIn: true)
        self.session = session
        let clock = clock
        let keychain = InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly)
        self.keychain = keychain
        let keyring = SecureChannelKeyring(
            keychain: keychain, userIdentityStore: session.userIdentityStore, now: { clock.now }
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        try keyring.pinAgentKey(agent.key.publicKey, userId: user, agentId: agentId, replacing: false)
        self.keyring = keyring
        plain = FakeWebSocketTransportFactory()
        let reporter = SecureChannelReporter()
        self.reporter = reporter
        let deviceId = deviceId
        let transports = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: deviceId, name: "iPhone") },
            reporter: reporter
        )
        self.transports = transports
        let requests = SecureRequestRouter(keyring: keyring, transports: transports)
        self.requests = requests
        // One keychain for the keys and the order state, as in the app.
        let queue = SecureOrderQueue(keychain: keychain)
        self.queue = queue
        orders = SecureDeviceOrders(
            keyring: keyring,
            requests: requests,
            queue: queue,
            tokenStore: session.tokenStore,
            agentTokens: FakeAgentTokens(),
            userToken: { "user-token" },
            mintToken: { _, _ in "minted" },
            relayServerURL: { "https://relay.test" }
        )
        let status = SecureChannelStatus(keyring: keyring, orderQueue: queue, isAgentOnline: { [applied] in applied.isOnline($0) })
        let (states, sink) = AsyncStream.makeStream(of: AuthState.self)
        authStates = sink
        status.start(reports: reporter.reports, authStates: states)
        self.status = status
    }

    override func tearDown() async throws {
        connections.forEach { $0.cancel() }
        collectors.forEach { $0.cancel() }
        authStates?.finish()
        restartedAuthStates.forEach { $0.finish() }
        await requests.closeAll()
        await orders.forgetTokens()
        try await super.tearDown()
    }

    private func until(_ what: String, timeout: Duration = .seconds(20), _ condition: () -> Bool) async throws {
        let deadline = ContinuousClock.now.advanced(by: timeout)
        while !condition() {
            guard ContinuousClock.now < deadline else { throw WaitTimeout(what: what) }
            try await Task.sleep(for: .milliseconds(2))
        }
    }

    /// A ticket in the form that an approving device makes. Each call gives another text.
    private func makeTicket() throws -> String {
        try ApprovalTicket.make(
            approverKey: X25519KeyPair(),
            agentKey: agent.key.publicKey,
            agentId: agentId,
            deviceKey: try XCTUnwrap(keyring.existingDeviceKey(userId: user)).publicKey,
            platform: DeviceHello.platformIOS,
            deviceId: deviceId,
            orderedAt: SecureDeviceOrders.unixSeconds(clock.now)
        )
    }

    private func hold(_ ticket: String, approvedBy: String = "Pixel") throws {
        try keyring.storeApprovalTicket(ticket, approvedBy: approvedBy, userId: user, agentId: agentId)
    }

    private var held: String? { keyring.heldApprovalTicket(agentId: agentId)?.ticket.ticket }

    private var fingerprint: String { SecureChannelKeyring.fingerprint(of: agent.key.publicKey) }

    private var state: SecureChannelState { status.state(agentId: agentId, protocolVersion: 8) }

    /// The agent's side of one `requests` connection, up to the open request.
    private func agentSide(of socket: FakeWebSocketConnection) async throws -> (SecureChannel, [String: String]) {
        socket.emit(.opened)
        try await until("handshake message 1") { socket.sentBinaries.count >= 1 }
        let accepted = try agent.accept(
            message1: socket.sentBinaries[0],
            prologue: try SecureChannelWire.prologue(purpose: .requests, agentId: agentId, sessionId: "")
        )
        socket.emit(.binary(accepted.message2))
        try await until("the open request") { socket.sentBinaries.count >= 2 }
        let opened = try XCTUnwrap(accepted.channel.open(socket.sentBinaries[1]))
        let request = try XCTUnwrap(JSONSerialization.jsonObject(with: opened) as? [String: String])
        return (accepted.channel, request)
    }

    /// A new `requests` connection of the factory, after its open request reached the agent.
    private func openRequestsConnection() async throws -> Carrier {
        let connection = try XCTUnwrap(
            transports.makeRequestsConnection(agentId: agentId, relayServerURL: "https://relay.test", token: "t")
        )
        connections.append(connection)
        let socket = try XCTUnwrap(plain.connections.last)
        let log = EventLog()
        let events = connection.events
        collectors.append(Task {
            for await event in events { log.append(event) }
        })
        connection.start()
        let (channel, request) = try await agentSide(of: socket)
        return Carrier(socket: socket, channel: channel, request: request, log: log)
    }

    /// Ends the connection and waits until this device read the end. The key
    /// ring is up to date then: a connection deletes its ticket before it
    /// tells its owner. The status takes the reports in order, so after the
    /// marker it has applied the report of this connection too.
    private func finish(_ carrier: Carrier, with end: End) async throws {
        switch end {
        case .result(let json):
            carrier.socket.emit(.binary(try carrier.channel.seal(Data(json.utf8))[0]))
        case .closed(let code):
            carrier.socket.emit(.closed(code: code, reason: ""))
        }
        try await until("the end of the connection: \(end)") { carrier.log.settled }
        try await settle(reporter)
    }

    /// Waits until the status of `reporter` applied every report that it has now.
    private func settle(_ reporter: SecureChannelReporter) async throws {
        markers += 1
        let marker = "marker-\(markers)"
        reporter.report(.handshakeFailed(agentId: marker))
        try await until("the status reads its reports") { applied.seen.contains(marker) }
    }

    /// The status after an app restart: the same stores, nothing in memory,
    /// and no read of the stores yet. Its connections report to `reporter`.
    private func statusAfterRestart() -> (status: SecureChannelStatus, reporter: SecureChannelReporter) {
        keyring.forgetCachedKeys()
        let restarted = SecureChannelStatus(keyring: keyring, orderQueue: queue, isAgentOnline: { [applied] in applied.isOnline($0) })
        let reporter = SecureChannelReporter()
        let (states, sink) = AsyncStream.makeStream(of: AuthState.self)
        restartedAuthStates.append(sink)
        restarted.start(reports: reporter.reports, authStates: states)
        return (restarted, reporter)
    }

    /// The computer refuses a ticket of this device. Returns the ticket.
    private func refuse(reason: String) async throws -> String {
        let ticket = try makeTicket()
        try hold(ticket)
        status.refresh()
        let carrier = try await openRequestsConnection()
        try await finish(
            carrier, with: .result(#"{"ok":false,"error":"approval_refused","reason":"\#(reason)"}"#)
        )
        XCTAssertEqual(carrier.request["approval_ticket"], ticket)
        return ticket
    }

    private var storedRefusals: [String: String] {
        get throws { try queue.approvalRefusals(userId: user) }
    }

    /// The new device's side of an approval, on the stores of this test.
    private func makeLinking() -> SecureDeviceLinking {
        SecureDeviceLinking(
            keyring: keyring,
            centralAPI: CentralAPI(
                centralServerURL: "https://relay.test",
                sessionInvalidator: FakeSessionInvalidator(),
                client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
            ),
            userIdentityStore: session.userIdentityStore,
            sessionManager: session.sessionManager,
            orderQueue: queue,
            transports: transports,
            requests: requests,
            orders: orders,
            deviceId: { [deviceId] in deviceId },
            deviceName: { "iPhone" }
        )
    }

    /// A link of this device that reads tickets.
    private func makeLink() throws -> SecureDeviceLinking.Link {
        SecureDeviceLinking.Link(
            userId: user,
            code: ApprovalCode(
                linkId: String(repeating: "c", count: 32),
                expUnix: SecureDeviceOrders.unixSeconds(clock.now) + 600,
                deviceKey: DeviceLink.hex(try XCTUnwrap(keyring.existingDeviceKey(userId: user)).publicKey),
                linkSecret: String(repeating: "ab", count: DeviceLink.secretLength),
                deviceId: deviceId,
                platform: DeviceHello.platformIOS,
                name: "iPhone",
                caps: [DeviceLink.ticketCap]
            ),
            text: "",
            expiresAt: clock.now + 600
        )
    }

    /// Pairing order: the `requests` connection with the ticket completes
    /// before any other connection to the agent opens. It opens by itself for
    /// a computer that the list shows online, with no order in the queue.
    func testOnlyTheRequestsConnectionOpensWhileATicketIsHeldAndItsOpenRequestCarriesTheTicket() async throws {
        let ticket = try makeTicket()
        try hold(ticket)
        let sessionIO = try XCTUnwrap(URL(string: "wss://relay.test/relay/ws/secure/A1/session_io?token=t&session_id=s-1"))
        let events = try XCTUnwrap(URL(string: "wss://relay.test/relay/ws/secure/A1/events?token=t"))
        func listed(online: Bool) -> [AgentSummaryResponse] {
            [
                AgentSummaryResponse(
                    agent_id: agentId, name: "Desk", online: online, created_at: "2026-01-01T00:00:00Z",
                    last_seen_at: nil
                ),
            ]
        }

        XCTAssertTrue(transports.makeConnection(url: sessionIO) is RefusedTransportConnection)
        XCTAssertTrue(transports.makeConnection(url: events) is RefusedTransportConnection)
        await orders.flushOnline(listed(online: false))
        let nothingOpened = await plain.assertNoConnection(beyond: 0)
        XCTAssertTrue(nothingOpened, "a socket opened for another purpose, or to a computer that is offline")

        await orders.flushOnline(listed(online: true))
        let socket = try await plain.connection(1)
        let (channel, request) = try await agentSide(of: socket)

        XCTAssertEqual(socket.url.path, "/relay/ws/secure/A1/requests")
        XCTAssertEqual(request, ["device_id": deviceId, "approval_ticket": ticket])
        XCTAssertEqual(held, ticket, "the ticket stays until the open result")

        socket.emit(.binary(try channel.seal(Data(#"{"ok":true}"#.utf8))[0]))
        try await until("the computer took the ticket") { held == nil }

        XCTAssertTrue(transports.makeConnection(url: sessionIO) is SecureWebSocketConnection)
        let next = try await openRequestsConnection()
        XCTAssertEqual(next.request, ["device_id": deviceId])
    }

    /// Only the open result `ok` and the open result `approval_refused` end a
    /// ticket. After any other end the next connection carries it again, and
    /// the state names what the computer said.
    func testATicketStaysAfterEveryEndOfItsConnectionButOkAndApprovalRefused() async throws {
        let ticket = try makeTicket()
        try hold(ticket)
        status.refresh()
        let carried = SecureChannelState.approvalCarried(fingerprint: fingerprint, approvedBy: "Pixel", online: true)
        XCTAssertEqual(state, carried)

        let kept: [(end: End, state: SecureChannelState)] = [
            (.closed(4012), carried),
            (.result(#"{"ok":false,"error":"open_refused"}"#), carried),
            (.result(#"{"ok":false,"error":"browsers_refused"}"#), .browsersRefused(fingerprint: fingerprint)),
            (
                .result(#"{"ok":false,"error":"device_not_enrolled"}"#),
                .approvalUnread(fingerprint: fingerprint, approvedBy: "Pixel")
            ),
        ]
        for (end, expected) in kept {
            let carrier = try await openRequestsConnection()
            XCTAssertEqual(carrier.request, ["device_id": deviceId, "approval_ticket": ticket], "\(end)")
            try await finish(carrier, with: end)

            XCTAssertEqual(held, ticket, "\(end)")
            XCTAssertEqual(state, expected, "\(end)")
        }

        let refused = try await openRequestsConnection()
        try await finish(
            refused, with: .result(#"{"ok":false,"error":"approval_refused","reason":"approver_not_enrolled"}"#)
        )
        let reason = SecureChannelState.approvalRefused(fingerprint: fingerprint, reason: .approverNotEnrolled)

        XCTAssertNil(held)
        XCTAssertEqual(state, reason)

        // The device is not on the list of the computer: the next open request
        // has no ticket, and its open result does not hide the reason.
        let later = try await openRequestsConnection()
        try await finish(later, with: .result(#"{"ok":false,"error":"device_not_enrolled"}"#))

        XCTAssertEqual(later.request, ["device_id": deviceId])
        XCTAssertEqual(state, reason)
        XCTAssertEqual(try keyring.pinnedAgentKey(userId: user, agentId: agentId), agent.key.publicKey)
    }

    /// A second approval can store a newer ticket while a connection with the
    /// older one is open. The end of that connection deletes only its own ticket.
    func testTheEndOfAConnectionDeletesOnlyTheTicketThatItCarried() async throws {
        let older = try makeTicket()
        try hold(older)
        let first = try await openRequestsConnection()
        let newer = try makeTicket()
        try hold(newer, approvedBy: "iPad")
        status.pinChanged(agentId: agentId)

        try await finish(
            first, with: .result(#"{"ok":false,"error":"approval_refused","reason":"order_out_of_date"}"#)
        )
        let afterTheOlderEnd = held
        let second = try await openRequestsConnection()
        try await finish(second, with: .result(#"{"ok":true}"#))

        XCTAssertEqual(first.request["approval_ticket"], older)
        XCTAssertEqual(afterTheOlderEnd, newer)
        XCTAssertEqual(second.request["approval_ticket"], newer)
        XCTAssertNil(held)
        XCTAssertEqual(state, .encrypted(fingerprint: fingerprint))
    }

    /// A ticket was made for one pinned key of one account. It goes with a
    /// different key, with the pin, at an account deletion and 30 days after it was
    /// stored, and none of these leaves it in the keychain.
    func testATicketLivesOnlyNextToItsPinAndFor30Days() throws {
        let ticket = try makeTicket()
        let otherKey = X25519KeyPair().publicKey
        let pinned = agent.key.publicKey

        XCTAssertThrowsError(
            try keyring.storeApprovalTicket(ticket, approvedBy: "Pixel", userId: user, agentId: "A2"),
            "a ticket for a computer with no pinned key"
        )
        XCTAssertEqual(try keyring.approvalTickets(), [:])

        try hold(ticket)
        try keyring.pinAgentKey(pinned, userId: user, agentId: agentId, replacing: true)
        XCTAssertEqual(held, ticket, "the same key again keeps the ticket")
        try keyring.pinAgentKey(otherKey, userId: user, agentId: agentId, replacing: true)
        XCTAssertNil(held, "a different key")
        try keyring.pinAgentKey(pinned, userId: user, agentId: agentId, replacing: true)
        XCTAssertNil(held, "a different key deleted the ticket")

        try hold(ticket)
        try SecureChannelKeyStore(keychain: keychain).unpinAgentKey(userId: user, agentId: agentId)
        keyring.forgetCachedKeys()
        try keyring.pinAgentKey(pinned, userId: user, agentId: agentId, replacing: false)
        XCTAssertNil(held, "the pin was removed")

        try hold(ticket)
        keyring.deleteAccount(userId: user)
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        try keyring.pinAgentKey(pinned, userId: user, agentId: agentId, replacing: false)
        XCTAssertNil(held, "an account deletion")

        try hold(ticket)
        clock.advance(by: ApprovalTicket.maxAge - 1)
        XCTAssertEqual(
            keyring.heldApprovalTicket(agentId: agentId)?.ticket,
            HeldApprovalTicket(ticket: ticket, approved_by: "Pixel", stored_at: clock.now - (ApprovalTicket.maxAge - 1))
        )
        clock.advance(by: 1)
        XCTAssertNil(held, "30 days")
        clock.advance(by: -ApprovalTicket.maxAge)
        XCTAssertEqual(try keyring.approvalTickets(), [:], "the ticket that was too old was deleted")
    }

    /// PROTOCOL.md "Secure channel device approval", new device: a key that
    /// differs from the pinned one needs the user's yes. Without it the pin
    /// stays, and no ticket made for the other key is stored.
    func testNoTicketIsStoredForAComputerWhoseDifferentKeyTheUserDidNotAccept() async throws {
        let otherKey = X25519KeyPair().publicKey
        let ticket = try makeTicket()
        let linked = LinkedAgents.Agent(
            agentId: agentId, agentKey: DeviceLink.hex(otherKey), order: .ticket, ticket: ticket
        )
        let linking = makeLinking()
        let link = try makeLink()

        let asked = await linking.pin(linked, approvedBy: "Pixel", link: link, replacing: false)
        let heldWithoutAYes = held
        let pinnedWithoutAYes = try keyring.pinnedAgentKey(userId: user, agentId: agentId)
        let accepted = await linking.pin(linked, approvedBy: "Pixel", link: link, replacing: true)

        XCTAssertEqual(asked, .confirmReplacement(
            savedFingerprint: fingerprint, newFingerprint: SecureChannelKeyring.fingerprint(of: otherKey)
        ))
        XCTAssertNil(heldWithoutAYes)
        XCTAssertEqual(pinnedWithoutAYes, agent.key.publicKey)
        XCTAssertEqual(accepted, .pinned)
        XCTAssertEqual(try keyring.pinnedAgentKey(userId: user, agentId: agentId), otherKey)
        XCTAssertEqual(
            keyring.heldApprovalTicket(agentId: agentId)?.ticket,
            HeldApprovalTicket(ticket: ticket, approved_by: "Pixel", stored_at: clock.now)
        )
    }

    /// A ticket is never a reason to block the keys: a ticket item that does
    /// not decode reads as no ticket, and the next ticket replaces it.
    func testATicketItemThatDoesNotDecodeBlocksNoKeyAndTheNextTicketReplacesIt() throws {
        let notATicket = Data(#"{"A1":"a ticket in another form"}"#.utf8)
        XCTAssertTrue(keychain.update(notATicket, forKey: "approval_tickets:\(user)"))
        keyring.forgetCachedKeys()
        status.refresh()

        guard case .secure = keyring.access(agentId: agentId) else {
            return XCTFail("the ticket item blocks the connections to the computer")
        }
        XCTAssertEqual(try keyring.approvalTickets(), [:])
        XCTAssertEqual(state, .encrypted(fingerprint: fingerprint))

        let ticket = try makeTicket()
        try hold(ticket)

        XCTAssertEqual(
            try keyring.approvalTickets(),
            [agentId: HeldApprovalTicket(ticket: ticket, approved_by: "Pixel", stored_at: clock.now)]
        )
    }

    /// After `approval_refused` the device is not on the list of the computer:
    /// after an app restart the computer says only `device_not_enrolled`. The
    /// reason code is stored for the account, so the state still names it,
    /// whichever comes first after the restart. The ticket is not stored.
    func testTheReasonOfARefusedApprovalHoldsAfterARestartAndTheTicketIsNotKept() async throws {
        let ticket = try await refuse(reason: "device_removed_later")
        let reason = SecureChannelState.approvalRefused(fingerprint: fingerprint, reason: .deviceRemovedLater)

        XCTAssertEqual(try storedRefusals, [agentId: "device_removed_later"])
        for item in keychain.allKeys {
            let stored = String(decoding: try XCTUnwrap(keychain.data(forKey: item)), as: UTF8.self)
            XCTAssertFalse(stored.contains(ticket), "\(item) holds the refused ticket")
        }

        let (readsFirst, itsReports) = statusAfterRestart()
        readsFirst.refresh()
        let afterTheRead = readsFirst.state(agentId: agentId, protocolVersion: 8)
        itsReports.report(.refused(agentId: agentId, .deviceNotEnrolled))
        try await settle(itsReports)

        XCTAssertEqual(afterTheRead, reason)
        XCTAssertEqual(readsFirst.state(agentId: agentId, protocolVersion: 8), reason)

        let (isToldFirst, reports) = statusAfterRestart()
        reports.report(.refused(agentId: agentId, .deviceNotEnrolled))
        try await settle(reports)
        isToldFirst.refresh()

        XCTAssertEqual(isToldFirst.state(agentId: agentId, protocolVersion: 8), reason)
        XCTAssertEqual(try storedRefusals, [agentId: "device_removed_later"])
    }

    /// A stored reason ends with the refusal: when a pin is written for the
    /// computer, at the open result `ok`, at a new approval and at an account deletion.
    /// A restart after any of them does not bring the old reason back.
    func testAStoredRefusalReasonGoesWithANewPinAnOpenResultOkANewApprovalAndAnAccountDeletion() async throws {
        _ = try await refuse(reason: "approver_not_enrolled")
        XCTAssertEqual(try storedRefusals, [agentId: "approver_not_enrolled"])
        // The user pairs at the computer before this start read the reason.
        let (paired, _) = statusAfterRestart()
        paired.pinChanged(agentId: agentId)
        let afterThePin = try storedRefusals
        status.pinChanged(agentId: agentId)

        XCTAssertEqual(afterThePin, [:], "a pin was written")
        XCTAssertEqual(paired.state(agentId: agentId, protocolVersion: 8), .encrypted(fingerprint: fingerprint))

        _ = try await refuse(reason: "order_out_of_date")
        XCTAssertEqual(try storedRefusals, [agentId: "order_out_of_date"])
        let opened = try await openRequestsConnection()
        try await finish(opened, with: .result(#"{"ok":true}"#))

        XCTAssertEqual(try storedRefusals, [:], "the open result ok")
        XCTAssertEqual(state, .encrypted(fingerprint: fingerprint))

        _ = try await refuse(reason: "ticket_invalid")
        XCTAssertEqual(try storedRefusals, [agentId: "ticket_invalid"])
        let again = LinkedAgents.Agent(
            agentId: agentId, agentKey: DeviceLink.hex(agent.key.publicKey), order: .ticket, ticket: try makeTicket()
        )
        let link = try makeLink()
        let approvedAgain = await makeLinking().pin(again, approvedBy: "iPad", link: link, replacing: false)
        let afterTheApproval = try storedRefusals
        let (approved, _) = statusAfterRestart()
        approved.refresh()
        status.pinChanged(agentId: agentId)

        XCTAssertEqual(approvedAgain, .unchanged)
        XCTAssertEqual(afterTheApproval, [:], "a new approval")
        XCTAssertEqual(
            approved.state(agentId: agentId, protocolVersion: 8),
            .approvalCarried(fingerprint: fingerprint, approvedBy: "iPad", online: true)
        )

        _ = try await refuse(reason: "approver_is_browser")
        XCTAssertEqual(try storedRefusals, [agentId: "approver_is_browser"])
        keyring.deleteAccount(userId: user)
        let itemAfterDeletion = keychain.read(forKey: SecureOrderQueue.refusalsItem(user))
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        try keyring.pinAgentKey(agent.key.publicKey, userId: user, agentId: agentId, replacing: false)
        let (signedInAgain, _) = statusAfterRestart()
        signedInAgain.refresh()

        XCTAssertEqual(itemAfterDeletion, .notFound, "an account deletion")
        XCTAssertEqual(signedInAgain.state(agentId: agentId, protocolVersion: 8), .encrypted(fingerprint: fingerprint))
    }
}
