import CryptoKit
import XCTest
@testable import Mobaide

/// The approving device's choice for each computer (PROTOCOL.md, "Secure channel device approval",
/// "Approving device"): a ticket only when the new device and the computer both read tickets, else
/// the add order. Each computer is offline, so an add order can only wait in the queue.
final class SecureDeviceApprovalTests: XCTestCase {
    private let user = "u1"
    private let approvedAt = Date(timeIntervalSince1970: 1_800_000_000)
    private let newDeviceKey = X25519KeyPair().publicKey
    private let newDeviceId = "6ba7b810-9dad-11d1-80b4-00c04fd430c8"
    private let secret = Data((0..<UInt8(DeviceLink.secretLength)).map { $0 })
    private let desk = TestSecureAgent()
    private let laptop = TestSecureAgent()
    private let tower = TestSecureAgent()
    private var keyring: SecureChannelKeyring!
    private var userIdentityStore: UserIdentityStore!
    private var plain: FakeWebSocketTransportFactory!
    private var queue: SecureOrderQueue!
    private var orders: SecureDeviceOrders!

    override func setUpWithError() throws {
        try super.setUpWithError()
        StubURLProtocol.reset()
        let session = SessionHarness(userLoggedIn: true)
        userIdentityStore = session.userIdentityStore
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: session.userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        for (agentId, agent) in [("A1", desk), ("A2", laptop), ("A3", tower)] {
            try keyring.pinAgentKey(agent.key.publicKey, userId: user, agentId: agentId, replacing: false)
        }
        self.keyring = keyring
        plain = FakeWebSocketTransportFactory()
        let transports = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
        )
        queue = SecureOrderQueue(keychain: InMemoryKeychainStore())
        orders = SecureDeviceOrders(
            keyring: keyring,
            requests: SecureRequestRouter(keyring: keyring, transports: transports),
            queue: queue,
            tokenStore: session.tokenStore,
            agentTokens: FakeAgentTokens(),
            userToken: { "user-token" },
            mintToken: { _, _ in "minted" },
            relayServerURL: { "https://relay.test" }
        )
    }

    override func tearDown() async throws {
        await orders.forgetTokens()
        try await super.tearDown()
    }

    private func computer(_ agentId: String, _ name: String, readsTickets: Bool) -> AgentSummaryResponse {
        AgentSummaryResponse(
            agent_id: agentId, name: name, online: false, created_at: "2026-01-01T00:00:00Z", last_seen_at: nil,
            supports_device_orders: true, supports_approval_tickets: readsTickets
        )
    }

    /// The code of the new device, with the caps of a `MOBAE` code or with none.
    private func code(caps: [String]) -> ApprovalCode {
        ApprovalCode(
            linkId: String(repeating: "c", count: 32),
            expUnix: SecureDeviceOrders.unixSeconds(approvedAt) + 600,
            deviceKey: DeviceLink.hex(newDeviceKey),
            linkSecret: DeviceLink.hex(secret),
            deviceId: newDeviceId,
            platform: "android",
            name: "Pixel",
            caps: caps
        )
    }

    /// Approves `code` for these computers. Returns the outcome and what the
    /// new device opens from the sealed value that went to the relay.
    /// `sealAnswer` is the relay's answer to the sealed value.
    private func approve(
        _ code: ApprovalCode, computers: [AgentSummaryResponse], sealAnswer: Int = 204
    ) async throws -> (outcome: SecureDeviceApproval.Outcome, linked: LinkedAgents) {
        StubURLProtocol.enqueue(status: sealAnswer, body: "")
        var approval = SecureDeviceApproval(
            keyring: keyring,
            orders: orders,
            centralAPI: CentralAPI(
                centralServerURL: "https://relay.test",
                sessionInvalidator: FakeSessionInvalidator(),
                client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
            ),
            userIdentityStore: userIdentityStore,
            deviceName: { "iPhone" },
            loadAgents: { computers },
            secureState: { _ in .encrypted(fingerprint: "fp") }
        )
        approval.now = { [approvedAt] in approvedAt }

        let outcome = await approval.approve(code)
        let request = try WireJSON.decoder().decode(
            DeviceLinkSealRequest.self, from: try XCTUnwrap(StubURLProtocol.bodies.last)
        )
        let linked = try DeviceLink.open(request.sealed, secret: secret, linkId: code.linkId, deviceKey: newDeviceKey)
        return (outcome, linked)
    }

    private func queuedOrders(_ agentId: String) throws -> Int {
        try queue.entries(userId: user, agentId: agentId).count
    }

    /// Opens a ticket as the agent does: with the agent's own key, and with
    /// the agent ID, the approver key and the new device key as associated data.
    private func openAsAgent(_ ticket: String, agent: TestSecureAgent, agentId: String) throws -> [String: AnyHashable] {
        let raw = try XCTUnwrap(DeviceLink.base64URLDecode(ticket))
        let approverKey = Data(raw.dropFirst().prefix(Noise.dhLength))
        let plaintext = try AES.GCM.open(
            try AES.GCM.SealedBox(combined: Data(raw.dropFirst(1 + Noise.dhLength))),
            using: try ApprovalTicket.key(privateKey: agent.key, publicKey: approverKey),
            authenticating: try ApprovalTicket.associatedData(
                agentId: agentId, approverKey: approverKey, deviceKey: newDeviceKey
            )
        )
        XCTAssertEqual(approverKey, try keyring.existingDeviceKey(userId: user)?.publicKey)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: plaintext) as? [String: AnyHashable])
    }

    func testAComputerGetsATicketAndNoAddOrderOnlyWhenItAndTheNewDeviceReadTickets() async throws {
        // This device waits for its own approval at the third computer.
        try keyring.storeApprovalTicket(
            try ApprovalTicket.make(
                approverKey: X25519KeyPair(),
                agentKey: tower.key.publicKey,
                agentId: "A3",
                deviceKey: try XCTUnwrap(keyring.existingDeviceKey(userId: user)).publicKey,
                platform: DeviceHello.platformIOS,
                deviceId: "0f8fad5b-d9cb-469f-a165-70867728950e",
                orderedAt: SecureDeviceOrders.unixSeconds(approvedAt)
            ),
            approvedBy: "iPad", userId: user, agentId: "A3"
        )

        let (outcome, linked) = try await approve(code(caps: [DeviceLink.ticketCap]), computers: [
            computer("A1", "Desk", readsTickets: true),
            computer("A2", "Laptop", readsTickets: false),
            computer("A3", "Tower", readsTickets: true),
        ])

        XCTAssertEqual(outcome, .done([
            SecureDeviceApproval.ComputerResult(agentId: "A1", name: "Desk", outcome: .carried),
            SecureDeviceApproval.ComputerResult(agentId: "A2", name: "Laptop", outcome: .waiting),
            SecureDeviceApproval.ComputerResult(agentId: "A3", name: "Tower", outcome: .refused(.notEnrolledHere)),
        ]))
        let carried = try XCTUnwrap(linked.agents.first { $0.agentId == "A1" })
        XCTAssertEqual(linked.agents, [
            LinkedAgents.Agent(
                agentId: "A1", agentKey: DeviceLink.hex(desk.key.publicKey), order: .ticket, ticket: carried.ticket
            ),
            LinkedAgents.Agent(agentId: "A2", agentKey: DeviceLink.hex(laptop.key.publicKey), order: .queued),
        ])
        XCTAssertEqual(try openAsAgent(try XCTUnwrap(carried.ticket), agent: desk, agentId: "A1"), [
            "v": 1,
            "platform": "android",
            "device_id": newDeviceId,
            "ordered_at": SecureDeviceOrders.unixSeconds(approvedAt),
        ])
        XCTAssertEqual(try queuedOrders("A1"), 0, "an add order waits for a computer that gets a ticket")
        XCTAssertEqual(try queuedOrders("A2"), 1)
        XCTAssertEqual(try queuedOrders("A3"), 0)
        XCTAssertTrue(plain.connections.isEmpty, "a connection opened to a computer that is offline")
    }

    /// A `MOBAD` code comes from a client that reads no tickets: a ticket in
    /// the sealed value would leave that device with no way to enrol.
    func testANewDeviceThatReadsNoTicketsGetsTheAddOrderForEveryComputer() async throws {
        let (outcome, linked) = try await approve(code(caps: []), computers: [
            computer("A1", "Desk", readsTickets: true),
            computer("A2", "Laptop", readsTickets: false),
        ])

        XCTAssertEqual(outcome, .done([
            SecureDeviceApproval.ComputerResult(agentId: "A1", name: "Desk", outcome: .waiting),
            SecureDeviceApproval.ComputerResult(agentId: "A2", name: "Laptop", outcome: .waiting),
        ]))
        XCTAssertEqual(linked.agents, [
            LinkedAgents.Agent(agentId: "A1", agentKey: DeviceLink.hex(desk.key.publicKey), order: .queued),
            LinkedAgents.Agent(agentId: "A2", agentKey: DeviceLink.hex(laptop.key.publicKey), order: .queued),
        ])
        XCTAssertEqual(try queuedOrders("A1"), 1)
        XCTAssertEqual(try queuedOrders("A2"), 1)
    }

    /// A ticket reaches its computer only through the new device. When the
    /// sealed value did not reach the relay, the ticket approved nothing, and
    /// the row of its computer says so. An add order that waits in the queue
    /// still enrols the new device, so its row and its queue entry stay.
    func testATicketThatDidNotReachTheNewDeviceApprovedNothingAndOnlyAnAddOrderStillCounts() async throws {
        let desk = computer("A1", "Desk", readsTickets: true)
        let laptop = computer("A2", "Laptop", readsTickets: false)
        let lost = SecureDeviceApproval.ComputerResult(
            agentId: "A1", name: "Desk", outcome: .refused(.ticketNotDelivered)
        )
        let waiting = SecureDeviceApproval.ComputerResult(agentId: "A2", name: "Laptop", outcome: .waiting)
        let cases: [(sealAnswer: Int, computers: [AgentSummaryResponse], expected: SecureDeviceApproval.Outcome)] = [
            (404, [desk], .notDelivered([lost], message: DeviceApprovalCopy.linkGone)),
            (404, [desk, laptop], .notDelivered([lost, waiting], message: DeviceApprovalCopy.linkGone)),
            (409, [desk, laptop], .notDelivered([lost, waiting], message: DeviceApprovalCopy.linkUsed)),
            (500, [desk], .notDelivered([lost], message: DeviceApprovalCopy.ticketsNotDelivered)),
            (500, [desk, laptop], .notDelivered([lost, waiting], message: DeviceApprovalCopy.notDelivered)),
        ]

        for (sealAnswer, computers, expected) in cases {
            let (outcome, linked) = try await approve(
                code(caps: [DeviceLink.ticketCap]), computers: computers, sealAnswer: sealAnswer
            )

            XCTAssertEqual(outcome, expected, "\(sealAnswer), \(computers.count) computers")
            XCTAssertEqual(
                linked.agents.first { $0.agentId == "A1" }?.order, .ticket,
                "the ticket was in the sealed value that the relay did not take"
            )
        }
        XCTAssertEqual(try queuedOrders("A1"), 0)
        XCTAssertEqual(try queuedOrders("A2"), 3, "one add order of each approval with the older computer")
    }
}
