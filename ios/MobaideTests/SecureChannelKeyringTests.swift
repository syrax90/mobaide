import XCTest
@testable import Mobaide

/// A keychain that can stop to answer reads and writes (`locked`: before the
/// first unlock after a restart) and can stop to delete (`keepsItems`).
private final class FaultyKeychainStore: KeychainStoring, @unchecked Sendable {
    let accessibility = KeychainAccessibility.afterFirstUnlockThisDeviceOnly
    private let items = InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly)
    private let state = NSLock()
    private var isLocked = false
    private var isKeeping = false
    private var reads = 0

    var readCount: Int { state.withLock { reads } }

    var locked: Bool {
        get { state.withLock { isLocked } }
        set { state.withLock { isLocked = newValue } }
    }

    var keepsItems: Bool {
        get { state.withLock { isKeeping } }
        set { state.withLock { isKeeping = newValue } }
    }

    func data(forKey key: String) -> Data? { locked ? nil : items.data(forKey: key) }
    func set(_ data: Data, forKey key: String) {
        if !locked { items.set(data, forKey: key) }
    }
    func removeValue(forKey key: String) {
        if !keepsItems { items.removeValue(forKey: key) }
    }
    func removeAll() { items.removeAll() }
    func read(forKey key: String) -> KeychainReadResult {
        state.withLock { reads += 1 }
        return locked ? .unavailable : items.read(forKey: key)
    }
    func add(_ data: Data, forKey key: String) -> Bool { !locked && items.add(data, forKey: key) }
    func update(_ data: Data, forKey key: String) -> Bool { !locked && items.update(data, forKey: key) }
}

/// `SecureChannelKeyring` answers "secure" or "blocked" for each agent. "Not
/// enrolled" is the reason only when the keys were read and no account on this
/// device has a pinned key for the agent. Every key is made at run time.
final class SecureChannelKeyringTests: XCTestCase {
    private let user = "user-1"
    private let otherUser = "user-2"
    private let agent = "agent-1"
    private var keychain: FaultyKeychainStore!
    private var identity: UserIdentityStore!

    override func setUp() {
        super.setUp()
        keychain = FaultyKeychainStore()
        identity = UserIdentityStore(keychain: InMemoryKeychainStore())
        signIn(user)
    }

    private func signIn(_ userId: String) {
        identity.saveUserSession(accessToken: "token", email: "user@test.local", userId: userId, role: "viewer")
    }

    private func keyring() -> SecureChannelKeyring {
        SecureChannelKeyring(keychain: keychain, userIdentityStore: identity)
    }

    private func agentKey() -> Data { X25519KeyPair().publicKey }

    /// A text for each answer, so that a test can compare it.
    private func answer(_ access: SecureChannelAccess) -> String {
        switch access {
        case .secure: "secure"
        case .blocked(let block): "blocked: \(block)"
        }
    }

    private func pin(_ keyring: SecureChannelKeyring, userId: String, agentId: String) throws -> Data {
        let key = agentKey()
        XCTAssertTrue(keyring.ensureDeviceKey(userId: userId))
        try keyring.pinAgentKey(key, userId: userId, agentId: agentId, replacing: false)
        return key
    }

    func testAnAgentWithNoPinIsBlockedAndALookupMakesNoKey() throws {
        let keyring = keyring()

        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: notEnrolled")
        XCTAssertNil(try keyring.existingDeviceKey(userId: user))
    }

    func testAPinnedAgentGetsTheSecureRouteWithTheKeysOfTheAccount() throws {
        let keyring = keyring()
        let key = try pin(keyring, userId: user, agentId: agent)

        guard case .secure(let deviceKey, let pinned) = keyring.access(agentId: agent) else {
            return XCTFail("a pinned agent must get the secure route")
        }
        XCTAssertEqual(pinned, key)
        XCTAssertEqual(deviceKey.publicKey, try keyring.existingDeviceKey(userId: user)?.publicKey)
        XCTAssertEqual(try keyring.pinnedAgentKeys(), [agent: key])
        XCTAssertEqual(answer(keyring.access(agentId: "agent-2")), "blocked: notEnrolled")
    }

    func testAPinOfAnotherAccountOnThisDeviceIsItsOwnReason() throws {
        let keyring = keyring()
        _ = try pin(keyring, userId: otherUser, agentId: agent)

        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: otherAccount")
        XCTAssertEqual(try keyring.agentsPinnedByOtherAccounts(), [agent])
        XCTAssertEqual(answer(keyring.access(agentId: "agent-2")), "blocked: notEnrolled")
    }

    func testAKeychainThatCannotBeReadBlocksEveryAgentAndMakesNoKey() throws {
        let keyring = keyring()
        _ = try pin(keyring, userId: user, agentId: agent)

        keychain.locked = true
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: keysUnreadable")
        XCTAssertEqual(answer(keyring.access(agentId: "agent-2")), "blocked: keysUnreadable")
        XCTAssertFalse(keyring.ensureDeviceKey(userId: otherUser))
        XCTAssertThrowsError(try keyring.pinnedAgentKeys())

        keychain.locked = false
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "secure")
        XCTAssertNil(try keyring.existingDeviceKey(userId: otherUser))
    }

    func testAPinWithNoDeviceKeyIsAnErrorAndNotAReasonToMakeAKey() throws {
        let keyring = keyring()
        try keyring.pinAgentKey(agentKey(), userId: user, agentId: agent, replacing: false)

        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: keysUnreadable")
        XCTAssertNil(try keyring.existingDeviceKey(userId: user))
    }

    func testAnIDThatIsNotValidOrNoAccountBlocks() throws {
        let keyring = keyring()

        XCTAssertEqual(answer(keyring.access(agentId: "agent/../1")), "blocked: invalidAgent")
        XCTAssertEqual(answer(keyring.access(agentId: "")), "blocked: invalidAgent")
        XCTAssertThrowsError(try keyring.pinAgentKey(agentKey(), userId: user, agentId: "a b", replacing: false))
        XCTAssertThrowsError(try keyring.pinAgentKey(agentKey(), userId: "user 1", agentId: agent, replacing: false))

        signIn("user 1")
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: signedOut")
        identity.clearUserSession()
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: signedOut")
    }

    func testAnEnrolmentHoldsEveryOtherConnectionToThatAgent() {
        let keyring = keyring()

        keyring.beginEnrolment(agentId: agent)
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: enrolling")
        XCTAssertEqual(answer(keyring.access(agentId: "agent-2")), "blocked: notEnrolled")

        keyring.endEnrolment(agentId: agent)
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: notEnrolled")
    }

    func testADifferentKeyReplacesAPinOnlyWhenTheUserConfirmed() throws {
        let keyring = keyring()
        let first = try pin(keyring, userId: user, agentId: agent)
        let second = agentKey()

        XCTAssertThrowsError(try keyring.pinAgentKey(second, userId: user, agentId: agent, replacing: false))
        XCTAssertEqual(try keyring.pinnedAgentKey(userId: user, agentId: agent), first)

        try keyring.pinAgentKey(second, userId: user, agentId: agent, replacing: true)
        XCTAssertEqual(try keyring.pinnedAgentKey(userId: user, agentId: agent), second)
    }

    func testAnAccountDeletionDeletesTheKeysOfThatAccountAndItsHoldOnTheAgent() throws {
        let keyring = keyring()
        _ = try pin(keyring, userId: user, agentId: agent)
        XCTAssertTrue(keyring.ensureDeviceKey(userId: otherUser))

        keyring.deleteAccount(userId: user)

        XCTAssertNil(try keyring.existingDeviceKey(userId: user))
        XCTAssertNil(try keyring.pinnedAgentKey(userId: user, agentId: agent))
        XCTAssertNotNil(try keyring.existingDeviceKey(userId: otherUser))
        signIn(otherUser)
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: notEnrolled")
    }

    func testADeleteThatDidNotHoldFinishesBeforeAnyKeyIsUsedAgain() throws {
        let first = keyring()
        _ = try pin(first, userId: user, agentId: agent)
        let oldDeviceKey = try XCTUnwrap(first.existingDeviceKey(userId: user)).publicKey

        keychain.keepsItems = true
        first.deleteAccount(userId: user)
        XCTAssertEqual(answer(first.access(agentId: agent)), "blocked: keysUnreadable")
        XCTAssertFalse(first.ensureDeviceKey(userId: user))

        // The next start of the app, with a keychain that deletes again.
        keychain.keepsItems = false
        let next = keyring()
        XCTAssertEqual(answer(next.access(agentId: agent)), "blocked: notEnrolled")
        XCTAssertTrue(next.ensureDeviceKey(userId: user))
        XCTAssertNotEqual(try next.existingDeviceKey(userId: user)?.publicKey, oldDeviceKey)
    }

    /// Every agent API call and every socket asks for a decision, so a
    /// decision must not read the keychain each time. A write of the key ring
    /// must still show in the next decision.
    func testADecisionReadsTheKeychainOnceUntilTheKeyRingWrites() throws {
        let keyring = keyring()
        _ = try pin(keyring, userId: user, agentId: agent)
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "secure")
        let reads = keychain.readCount

        for _ in 0..<5 {
            XCTAssertEqual(answer(keyring.access(agentId: agent)), "secure")
            XCTAssertEqual(answer(keyring.access(agentId: "agent-2")), "blocked: notEnrolled")
        }
        XCTAssertEqual(keychain.readCount, reads)

        try keyring.pinAgentKey(agentKey(), userId: user, agentId: "agent-2", replacing: false)
        XCTAssertEqual(answer(keyring.access(agentId: "agent-2")), "secure")
        keyring.deleteAccount(userId: user)
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: notEnrolled")

        signIn(otherUser)
        _ = try pin(keyring, userId: user, agentId: agent)
        XCTAssertEqual(answer(keyring.access(agentId: agent)), "blocked: otherAccount")
    }

    func testAllAccountsAreAskedForTheKeysPinnedForAnAgent() throws {
        let keyring = keyring()
        let own = try pin(keyring, userId: user, agentId: agent)
        let other = try pin(keyring, userId: otherUser, agentId: agent)

        XCTAssertEqual(try keyring.pinnedAgentKeysOfAllAccounts(agentId: agent, first: user), [own, other])
        XCTAssertEqual(try keyring.pinnedAgentKeysOfAllAccounts(agentId: "agent-2", first: user), [])
    }

    func testTheFingerprintIsTheTextThatTheAgentCommandPrints() {
        XCTAssertEqual(
            SecureChannelKeyring.fingerprint(of: Data(count: 32)),
            "6668 7aad f862 bd77 6c8f c18b 8e9f 8e20 0897 1485 6ee2 33b3 902a 591d 0d5f 2925"
        )
    }
}
