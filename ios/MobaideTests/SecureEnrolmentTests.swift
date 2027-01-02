import os
import XCTest
@testable import Mobaide

/// What `SecureEnrolment` decides before and around its one connection. The
/// agent side of the handshake is not played here: the socket under the
/// secure connection is a fake that the test closes.
final class SecureEnrolmentTests: XCTestCase {
    private let user = "u1"
    private let agent = "A1"
    private let secret = String(repeating: "b2", count: 32)
    private var session: SessionHarness!
    private var keyring: SecureChannelKeyring!
    private var plain: FakeWebSocketTransportFactory!
    private var minted: OSAllocatedUnfairLock<Int>!
    private var enrolment: SecureEnrolment!

    override func setUp() {
        super.setUp()
        makeEnrolment(userLoggedIn: true)
    }

    private func makeEnrolment(userLoggedIn: Bool) {
        session = SessionHarness(userLoggedIn: userLoggedIn)
        keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: session.userIdentityStore
        )
        plain = FakeWebSocketTransportFactory()
        let transports = SecureTransportFactory(
            plain: plain,
            keyring: keyring,
            device: { SecureDeviceIdentity(id: "0f8fad5b-d9cb-469f-a165-70867728950e", name: "iPhone") }
        )
        let mintCalls = OSAllocatedUnfairLock(initialState: 0)
        minted = mintCalls
        enrolment = SecureEnrolment(
            keyring: keyring,
            transports: transports,
            requests: SecureRequestRouter(keyring: keyring, transports: transports),
            sessionManager: session.sessionManager,
            userIdentityStore: session.userIdentityStore,
            tokenStore: session.tokenStore,
            agentTokens: FakeAgentTokens(),
            mintToken: { _, _ in
                mintCalls.withLock { $0 += 1 }
                return "minted"
            },
            relayServerURL: { "https://relay.test" }
        )
    }

    private func enrol(agentId: String? = nil, key: Data, replacingPin: Bool = false) async -> SecureEnrolment.Outcome {
        await enrolment.enrol(
            agentId: agentId ?? agent, agentKey: key, pairingSecret: secret, replacingPin: replacingPin
        )
    }

    private func assertNothingWasSent(file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(plain.connections.isEmpty, "a socket was opened", file: file, line: line)
        XCTAssertEqual(minted.withLock { $0 }, 0, "a token was minted", file: file, line: line)
    }

    /// Only a sign-in and an app start make the device key. A key made here
    /// could come back after a sign-out deleted it.
    func testAnEnrolmentNeverMakesADeviceKey() async throws {
        let outcome = await enrol(key: X25519KeyPair().publicKey)

        XCTAssertEqual(outcome, .failed(.noDeviceKey))
        XCTAssertNil(try keyring.existingDeviceKey(userId: user))
        assertNothingWasSent()
    }

    func testADifferentPinnedKeyAsksTheUserWithBothFingerprintsAndSendsNothing() async throws {
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        let pinned = X25519KeyPair().publicKey
        let fromTheCode = X25519KeyPair().publicKey
        try keyring.pinAgentKey(pinned, userId: user, agentId: agent, replacing: false)

        let outcome = await enrol(key: fromTheCode)

        XCTAssertEqual(
            outcome,
            .confirmReplacement(
                savedFingerprint: SecureChannelKeyring.fingerprint(of: pinned),
                newFingerprint: SecureChannelKeyring.fingerprint(of: fromTheCode)
            )
        )
        XCTAssertEqual(try keyring.pinnedAgentKey(userId: user, agentId: agent), pinned)
        assertNothingWasSent()
    }

    /// The question is for the device, not for the account: the relay chooses
    /// the user ID, so a different key under any account here must be asked for.
    func testADifferentKeyPinnedByAnotherAccountOnThisDeviceAlsoAsksTheUser() async throws {
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        let pinnedByOther = X25519KeyPair().publicKey
        let fromTheCode = X25519KeyPair().publicKey
        try keyring.pinAgentKey(pinnedByOther, userId: "u2", agentId: agent, replacing: false)

        let outcome = await enrol(key: fromTheCode)

        XCTAssertEqual(
            outcome,
            .confirmReplacement(
                savedFingerprint: SecureChannelKeyring.fingerprint(of: pinnedByOther),
                newFingerprint: SecureChannelKeyring.fingerprint(of: fromTheCode)
            )
        )
        XCTAssertNil(try keyring.pinnedAgentKey(userId: user, agentId: agent))
        XCTAssertEqual(try keyring.pinnedAgentKey(userId: "u2", agentId: agent), pinnedByOther)
        assertNothingWasSent()
    }

    func testTheSameKeyAsAnotherAccountPinnedAsksNothing() async throws {
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        let key = X25519KeyPair().publicKey
        try keyring.pinAgentKey(key, userId: "u2", agentId: agent, replacing: false)
        let enrolment = try XCTUnwrap(self.enrolment)
        let agent = agent
        let secret = secret

        async let outcome = enrolment.enrol(
            agentId: agent, agentKey: key, pairingSecret: secret, replacingPin: false
        )
        let socket = try await plain.connection(1)
        socket.emit(.closed(code: SecureChannelCloseCode.agentOffline, reason: ""))
        let result = await outcome

        XCTAssertEqual(result, .failed(.computerOffline), "the enrolment went on to its connection")
    }

    func testACodeThatIsNotValidOrNoAccountOpensNothing() async {
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))

        let badAgent = await enrol(agentId: "a/b", key: X25519KeyPair().publicKey)
        let shortKey = await enrol(key: Data(count: 31))
        XCTAssertEqual(badAgent, .failed(.invalidCode))
        XCTAssertEqual(shortKey, .failed(.invalidCode))
        assertNothingWasSent()

        makeEnrolment(userLoggedIn: false)
        let signedOut = await enrol(key: X25519KeyPair().publicKey)
        XCTAssertEqual(signedOut, .failed(.signedOut))
        assertNothingWasSent()
    }

    /// The pin comes only after the open result `ok`. A connection that ends
    /// before it pins nothing, and until it ends no other connection to the
    /// agent may open.
    func testAnEnrolmentThatDoesNotCompleteHoldsOtherConnectionsAndPinsNothing() async throws {
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        let enrolment = try XCTUnwrap(self.enrolment)
        let agent = agent
        let secret = secret
        let key = X25519KeyPair().publicKey

        async let outcome = enrolment.enrol(
            agentId: agent, agentKey: key, pairingSecret: secret, replacingPin: false
        )
        let socket = try await plain.connection(1)

        XCTAssertEqual(socket.url.absoluteString, "wss://relay.test/relay/ws/secure/A1/requests?token=minted")
        guard case .blocked(.enrolling) = keyring.access(agentId: agent) else {
            return XCTFail("another connection could open during the enrolment")
        }

        socket.emit(.closed(code: SecureChannelCloseCode.agentOffline, reason: ""))
        let result = await outcome

        XCTAssertEqual(result, .failed(.computerOffline))
        XCTAssertNil(try keyring.pinnedAgentKey(userId: user, agentId: agent))
        guard case .blocked(.notEnrolled) = keyring.access(agentId: agent) else {
            return XCTFail("the enrolment hold must end with the enrolment")
        }
        XCTAssertEqual(plain.connections.count, 1)
    }
}
