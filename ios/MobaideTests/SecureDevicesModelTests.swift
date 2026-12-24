import XCTest
@testable import Mobaide

/// A test-only agent on one `requests` connection: it answers the device list
/// read with its list, and each settings order with the answer that the test set.
private final class DeviceListAgent: @unchecked Sendable {
    let agent = TestSecureAgent()
    private let list: String
    private let lock = NSLock()
    private var settingsAnswer = (status: 200, body: "{}")
    private var seenSettings: [[String: Bool]] = []

    init(list: String) {
        self.list = list
    }

    /// The bodies of the settings orders, in the order they came.
    var settingsBodies: [[String: Bool]] { lock.withLock { seenSettings } }

    func answerSettings(status: Int, body: String) {
        lock.withLock { settingsAnswer = (status, body) }
    }

    func serve(_ socket: FakeWebSocketConnection, agentId: String) async throws {
        try await agent.serveRequests(on: socket, agentId: agentId) { request in
            let settings = request["path"] as? String == SecureDeviceOrders.settingsPath
            let (status, body) = lock.withLock { () -> (Int, String) in
                guard settings else { return (200, list) }
                seenSettings.append(request["body"] as? [String: Bool] ?? [:])
                return settingsAnswer
            }
            return (status, try JSONSerialization.jsonObject(with: Data(body.utf8)))
        }
    }
}

/// The question before strict mode turns on names the account's devices that
/// the computer will refuse (PROTOCOL.md "Secure channel strict mode"):
/// the account's devices whose ID is not on the computer's list.
@MainActor
final class SecureDevicesModelTests: XCTestCase {
    private let agentId = "A1"
    private let thisDeviceKey = String(repeating: "a", count: 64)
    private var orders: SecureDeviceOrders?
    private var agentTask: Task<Void, any Error>?

    override func tearDown() async throws {
        agentTask?.cancel()
        await orders?.forgetTokens()
        try await super.tearDown()
    }

    private func enrolled(_ deviceId: String) -> SecureDeviceRecord {
        SecureDeviceRecord(
            device_key: String(repeating: "a", count: 64), name: "iPhone", platform: "ios", device_id: deviceId,
            added_at: "2026-12-01T10:00:00Z", added_by: SecureDeviceRecord.addedByPairing, approved_by: nil,
            last_seen_at: nil
        )
    }

    private func account(_ deviceId: String, _ name: String?) -> DeviceResponse {
        DeviceResponse(device_id: deviceId, name: name, created_at: "2026-12-01T10:00:00Z", last_seen_at: nil)
    }

    /// The computer `A1`: online, pinned, browsers allowed, by default not in
    /// strict mode, and only this iPhone on its list.
    private func agentWithThisDevice(strictMode: Bool = false) -> DeviceListAgent {
        DeviceListAgent(list: """
            {"devices":[{"device_key":"\(thisDeviceKey)","name":"iPhone","platform":"ios",\
            "device_id":"0f8fad5b-d9cb-469f-a165-70867728950e","added_at":"2026-12-01T10:00:00Z",\
            "added_by":"pairing","approved_by":null,"last_seen_at":null}],\
            "refuse_browsers":false,"this_device":"\(thisDeviceKey)","strict_mode":\(strictMode)}
            """)
    }

    /// A model for that computer, not loaded yet, and the agent repository
    /// that lists the computer as `online`. `accountDevices` answers the
    /// account's device list on the relay.
    private func makeModel(
        _ agent: DeviceListAgent, accountDevices: (status: Int, body: String)?, online: Bool = true
    ) async throws -> (SecureDevicesModel, AgentRepository) {
        StubURLProtocol.reset()
        let harness = AgentHarness()
        let keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: harness.session.userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
        try keyring.pinAgentKey(agent.agent.key.publicKey, userId: "u1", agentId: agentId, replacing: false)
        let plain = FakeWebSocketTransportFactory()
        let transports = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
        )
        let orders = SecureDeviceOrders(
            keyring: keyring,
            requests: SecureRequestRouter(keyring: keyring, transports: transports),
            queue: SecureOrderQueue(keychain: InMemoryKeychainStore()),
            tokenStore: harness.session.tokenStore,
            agentTokens: FakeAgentTokens(),
            userToken: { "user-token" },
            mintToken: { _, _ in "minted" },
            relayServerURL: { "https://relay.test" }
        )
        self.orders = orders
        let status = SecureChannelStatus(keyring: keyring, isAgentOnline: { _ in true })
        status.refresh()
        StubURLProtocol.enqueue(
            status: 200,
            body: #"[{"agent_id":"A1","name":"Desk","online":\#(online),"created_at":"t","agent_protocol_version":8}]"#
        )
        try await harness.agentRepository.refreshAgents()
        if let accountDevices {
            StubURLProtocol.enqueue(status: accountDevices.status, body: accountDevices.body)
        }
        let agentId = agentId
        agentTask = Task {
            try await agent.serve(try await plain.connection(1, timeout: .seconds(30)), agentId: agentId)
        }
        let model = SecureDevicesModel(
            orders: orders,
            deviceRepository: harness.deviceRepository,
            status: status,
            agentRepository: harness.agentRepository,
            agentId: agentId
        )
        return (model, harness.agentRepository)
    }

    /// A loaded model for that computer.
    private func loadedModel(
        _ agent: DeviceListAgent, accountDevices: (status: Int, body: String)
    ) async throws -> SecureDevicesModel {
        let (model, _) = try await makeModel(agent, accountDevices: accountDevices)
        await model.load()
        XCTAssertEqual(model.availability, .loaded)
        XCTAssertEqual(model.strictMode, false)
        return model
    }

    func testTheDevicesThatLoseAccessAreTheAccountDevicesThatAreNotOnTheList() {
        let outsiders = SecureDevicesModel.devicesOutside(
            [
                account("0F8FAD5B-D9CB-469F-A165-70867728950E", "iPhone"),
                account("9b2d7c41-0000-4000-8000-000000000001", "Pixel"),
                account("5c6e1f20-0000-4000-8000-000000000002", "  "),
                account("7d1a0c33-0000-4000-8000-000000000003", nil),
                account("", "Old phone"),
            ],
            enrolled: [enrolled("0f8fad5b-d9cb-469f-a165-70867728950e"), enrolled("")]
        )

        XCTAssertEqual(
            outsiders, ["Pixel", "Unnamed device", "Unnamed device", "Old phone"],
            "a blank ID on the list matches no device"
        )
    }

    /// `AgentRepository` is not observable, so the section follows its agent
    /// list: a computer that comes back online has its list read again, and
    /// one that goes away shows as offline.
    func testTheListIsReadAgainEachTimeTheComputerGoesOnlineOrOffline() async throws {
        let agent = agentWithThisDevice()
        let (model, agents) = try await makeModel(agent, accountDevices: nil, online: false)
        let observer = Task { await model.observeOnline(agents.agents()) }
        defer { observer.cancel() }

        await waitUntil { model.availability == .offline }
        XCTAssertEqual(model.availability, .offline)

        await agents.updateAgentOnline(agentId: agentId, online: true, protocolVersion: nil)
        await waitUntil(timeout: .seconds(10)) { model.availability == .loaded }

        XCTAssertEqual(model.availability, .loaded)
        XCTAssertEqual(model.devices.map(\.device_key), [thisDeviceKey])

        await agents.updateAgentOnline(agentId: agentId, online: false, protocolVersion: nil)
        await waitUntil { model.availability == .offline }

        XCTAssertEqual(model.availability, .offline)
    }

    /// Turning strict mode on sends nothing until the user answers the
    /// question; then one settings order carries the browser choice.
    func testStrictModeOnSendsOneOrderAfterTheQuestion() async throws {
        let agent = agentWithThisDevice()
        agent.answerSettings(status: 200, body: #"{"strict_mode":true,"refuse_browsers":true}"#)
        let model = try await loadedModel(agent, accountDevices: (200, """
            [{"device_id":"0F8FAD5B-D9CB-469F-A165-70867728950E","name":"iPhone","created_at":"t","last_seen_at":null},
             {"device_id":"9b2d7c41-0000-4000-8000-000000000001","name":"Pixel","created_at":"t","last_seen_at":null}]
            """))

        model.askStrictMode()
        await waitUntil { model.strictConfirmation != nil }

        XCTAssertEqual(
            model.strictConfirmation,
            SecureDevicesModel.StrictConfirmation(outsiders: ["Pixel"], offersRefuseBrowsers: true, browsersEnrolled: false)
        )
        XCTAssertEqual(agent.settingsBodies, [], "nothing goes out before the answer")

        model.turnStrictModeOnConfirmed(refuseBrowsers: true)
        await waitUntil { model.savingStrictMode == nil }

        XCTAssertEqual(agent.settingsBodies, [["strict_mode": true, "refuse_browsers": true]])
        XCTAssertEqual(model.strictMode, true)
        XCTAssertEqual(model.refuseBrowsers, true)
        XCTAssertNil(model.savingRefuseBrowsers)
    }

    /// A computer in strict mode leaves it only at the computer: the switch
    /// asks nothing and sends nothing, and the text names the command.
    func testStrictModeThatIsOnCannotBeTurnedOffHere() async throws {
        let agent = agentWithThisDevice(strictMode: true)
        let (model, _) = try await makeModel(agent, accountDevices: nil)
        await model.load()
        XCTAssertEqual(model.availability, .loaded)
        XCTAssertEqual(model.strictMode, true)

        model.askStrictMode()

        XCTAssertFalse(model.checkingAccountDevices)
        XCTAssertNil(model.strictConfirmation)
        XCTAssertNil(model.savingStrictMode)
        XCTAssertEqual(agent.settingsBodies, [])
        XCTAssertEqual(model.strictMode, true)
        XCTAssertTrue(
            SecureDevicesCopy.strictOffAtComputer.contains("mobaide-agent mode compatible"),
            SecureDevicesCopy.strictOffAtComputer
        )
    }

    /// The order is not queued: when the computer refuses it, both switches go
    /// back and a text shows, never the wire code. The question still comes when the account's
    /// list cannot be read.
    func testARefusedStrictModeOrderPutsBothSwitchesBack() async throws {
        let agent = agentWithThisDevice()
        agent.answerSettings(status: 400, body: #"{"detail":"invalid_settings"}"#)
        let model = try await loadedModel(agent, accountDevices: (500, #"{"detail":"Internal Server Error"}"#))

        model.askStrictMode()
        await waitUntil { model.strictConfirmation != nil }

        XCTAssertEqual(
            model.strictConfirmation,
            SecureDevicesModel.StrictConfirmation(outsiders: nil, offersRefuseBrowsers: true, browsersEnrolled: false)
        )

        model.turnStrictModeOnConfirmed(refuseBrowsers: true)
        await waitUntil { model.savingStrictMode == nil }

        XCTAssertEqual(agent.settingsBodies, [["strict_mode": true, "refuse_browsers": true]])
        XCTAssertEqual(model.strictMode, false)
        XCTAssertEqual(model.refuseBrowsers, false)
        XCTAssertNil(model.savingRefuseBrowsers)
        XCTAssertEqual(model.message, SecureDevicesCopy.changeNotTaken)
    }
}
