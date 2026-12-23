import XCTest
@testable import Mobaide

/// An enrolment code (MOBA2 with an agent ID) through `AgentListModel`: the
/// code must not be expired and the computer must be in the account's list.
/// The relay URL of the code refuses nothing; it only selects the error text.
@MainActor
final class AgentListModelEnrolmentCodeTests: XCTestCase {
    private nonisolated static let fixedNow = Date(timeIntervalSince1970: 1000)
    private let key = String(repeating: "a1", count: 32)
    private let secret = String(repeating: "b2", count: 32)
    private var harness: AgentHarness!
    private var plain: FakeWebSocketTransportFactory!
    private var keyring: SecureChannelKeyring!

    override func setUp() {
        super.setUp()
        StubURLProtocol.reset()
        harness = AgentHarness()
        plain = FakeWebSocketTransportFactory()
        keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: harness.session.userIdentityStore
        )
        XCTAssertTrue(keyring.ensureDeviceKey(userId: "u1"))
    }

    private func makeModel(serverURL: String = "https://central.example.com") -> AgentListModel {
        let transports = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
        )
        let enrolment = SecureEnrolment(
            keyring: keyring,
            transports: transports,
            requests: SecureRequestRouter(keyring: keyring, transports: transports),
            sessionManager: harness.session.sessionManager,
            userIdentityStore: harness.session.userIdentityStore,
            tokenStore: harness.session.tokenStore,
            agentTokens: FakeAgentTokens(),
            mintToken: { _, _ in "minted" },
            relayServerURL: { serverURL }
        )
        return AgentListModel(
            agentRepository: harness.agentRepository,
            authRepository: harness.authRepository,
            trustKeyPinning: harness.trustKeyPinning,
            deviceIdentityStore: harness.deviceIdentityStore,
            tokenStore: harness.session.tokenStore,
            router: harness.router,
            secureEnrolment: enrolment,
            relayServerURL: serverURL,
            sleeper: ManualSleeper(),
            now: { Self.fixedNow }
        )
    }

    private func code(relay: String, agentId: String = "a1", exp: Int64 = 5000) -> String {
        "MOBA2|\(relay)||fp-1|\(exp)|\(key)|\(secret)|\(agentId)"
    }

    private func agentsJSON(id: String) -> String {
        #"[{"agent_id":"\#(id)","name":"Agent \#(id)","online":true,"created_at":"t"}]"#
    }

    private func errorText(_ model: AgentListModel) -> String? {
        if case .error(let message) = model.qrPairing { return message }
        return nil
    }

    /// The agent often knows the relay under another URL than the app (a dev
    /// proxy, a host alias, a separate web origin). That must not stop a code
    /// for a computer of this account.
    func testACodeWithAnotherRelayURLEnrolsWhenTheComputerIsInTheAccount() async throws {
        let model = makeModel()
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1"))

        model.onScanResult(code(relay: "http://10.0.2.2:8000"))
        let socket = try await plain.connection(1)

        XCTAssertEqual(socket.url.absoluteString, "wss://central.example.com/relay/ws/secure/a1/requests?token=minted")
        XCTAssertEqual(model.qrPairing, .securing(friendlyName: "Agent a1"))
        XCTAssertTrue(harness.trustKeyPinning.getPinned(relayUrl: "http://10.0.2.2:8000") == nil)
        socket.emit(.closed(code: SecureChannelCloseCode.agentOffline, reason: ""))
        await waitUntil { self.errorText(model) != nil }
    }

    func testAComputerThatIsNotInTheAccountIsRefusedAndTheRelayURLOnlySelectsTheText() async {
        let other = makeModel()
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "b2"))
        other.onScanResult(code(relay: "https://other.example.com"))
        await waitUntil { self.errorText(other) != nil }
        XCTAssertEqual(errorText(other), "This code is for a different server.")

        let same = makeModel()
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "b2"))
        same.onScanResult(code(relay: "https://CENTRAL.example.com/"))
        await waitUntil { self.errorText(same) != nil }
        XCTAssertEqual(errorText(same), SecureEnrolment.notInAccount)

        XCTAssertTrue(plain.connections.isEmpty, "no connection for a computer that is not in the account")
    }

    func testAServerURLThatCannotBeReadNeverGivesTheDifferentServerText() {
        for server in [nil, "", "   ", "not a url"] as [String?] {
            XCTAssertEqual(
                SecureEnrolment.notInListMessage(codeRelayURL: "https://relay.example.com", serverURL: server),
                SecureEnrolment.notInAccount
            )
        }
        XCTAssertEqual(
            SecureEnrolment.notInListMessage(codeRelayURL: "", serverURL: "https://relay.example.com"),
            SecureEnrolment.notInAccount
        )
        XCTAssertEqual(
            SecureEnrolment.notInListMessage(codeRelayURL: "https://a.example.com", serverURL: "https://b.example.com"),
            SecureEnrolment.otherServer
        )
    }

    func testTheCodeOfALaunchArgumentIsTakenOnceAndNotAfterAFailedList() async throws {
        AgentListModel.devPairingCodeTaken = false
        defer { AgentListModel.devPairingCodeTaken = false }
        let suite = "launch-code-\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        // An expired code: the scan path answers it at once.
        defaults.set(code(relay: "https://central.example.com", exp: 999), forKey: AgentListModel.devPairingCodeKey)

        let failed = makeModel()
        StubURLProtocol.enqueue(status: 500, body: "")
        await failed.refresh()
        failed.scanDevPairingCodeIfRequested(defaults: defaults)
        XCTAssertEqual(failed.qrPairing, .idle)

        let loaded = makeModel()
        StubURLProtocol.enqueue(status: 200, body: agentsJSON(id: "a1"))
        await loaded.refresh()
        loaded.scanDevPairingCodeIfRequested(defaults: defaults)
        XCTAssertEqual(errorText(loaded), SecureEnrolment.codeExpired)

        loaded.resetPairing()
        loaded.scanDevPairingCodeIfRequested(defaults: defaults)
        XCTAssertEqual(loaded.qrPairing, .idle)
    }

    func testAnExpiredCodeIsRefusedBeforeAnyLookup() {
        let model = makeModel()

        model.onScanResult(code(relay: "https://central.example.com", exp: 999))

        XCTAssertEqual(errorText(model), SecureEnrolment.codeExpired)
        XCTAssertTrue(StubURLProtocol.requests.isEmpty)
    }
}
