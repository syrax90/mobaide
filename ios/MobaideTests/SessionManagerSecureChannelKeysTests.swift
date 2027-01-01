import XCTest
@testable import Mobaide

/// Which teardown deletes the secure channel keys of an account: only an
/// account deletion that the user asked for on this device.
final class SessionManagerSecureChannelKeysTests: XCTestCase {
    private let user = "u1"
    private let agent = "A1"
    private var identity: UserIdentityStore!
    private var keychain: InMemoryKeychainStore!
    private var keyring: SecureChannelKeyring!
    private var sessionManager: SessionManager!

    override func setUp() {
        super.setUp()
        makeSession()
    }

    private func makeSession() {
        identity = UserIdentityStore(keychain: InMemoryKeychainStore())
        identity.saveUserSession(accessToken: "token", email: "user@test.local", userId: user, role: "user")
        keychain = InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly)
        keyring = SecureChannelKeyring(keychain: keychain, userIdentityStore: identity)
        sessionManager = SessionManager(
            tokenStore: TokenStore(keychain: InMemoryKeychainStore()),
            userIdentityStore: identity,
            preferencesStore: SessionHarness.isolatedPreferencesStore(),
            connectionStore: ConnectionStore(keychain: InMemoryKeychainStore()),
            secureChannelKeys: keyring
        )
    }

    private func makeKeys() throws {
        XCTAssertTrue(keyring.ensureDeviceKey(userId: user))
        try keyring.pinAgentKey(X25519KeyPair().publicKey, userId: user, agentId: agent, replacing: false)
    }

    private func assertKeys(exist: Bool, file: StaticString = #filePath, line: UInt = #line) throws {
        XCTAssertEqual(try keyring.existingDeviceKey(userId: user) != nil, exist, file: file, line: line)
        XCTAssertEqual(
            try keyring.pinnedAgentKey(userId: user, agentId: agent) != nil, exist, file: file, line: line
        )
    }

    private func signIn(_ userId: String) async throws {
        let identity = try XCTUnwrap(self.identity)
        await sessionManager.markUserLoggedIn(userId: userId) {
            identity.saveUserSession(accessToken: "token", email: "user@test.local", userId: userId, role: "user")
        }
    }

    /// The reported bug: after a sign-out, a session of another account and a
    /// new sign-in, every computer of the first account was "Not encrypted".
    func testASignOutKeepsTheComputersOfTheAccountEncryptedAlsoAfterAnotherAccountUsedTheDevice() async throws {
        await sessionManager.userLogout()
        try await signIn(user)
        let deviceKey = try XCTUnwrap(try keyring.existingDeviceKey(userId: user), "a sign-in makes the device key")
        let agentKey = X25519KeyPair().publicKey
        try keyring.pinAgentKey(agentKey, userId: user, agentId: agent, replacing: false)
        let queue = SecureOrderQueue(keychain: keychain)
        let order = SecureQueuedOrder(
            agent_id: agent, path: "/api/secure/devices/remove", body: Data("{}".utf8), request_id: "r-1",
            created_at: Date()
        )
        try queue.append(order, userId: user)

        await sessionManager.userLogout()
        guard case .blocked(.signedOut) = keyring.access(agentId: agent) else {
            return XCTFail("a signed-out device opens no connection")
        }

        // The other account gets nothing of the first one, and no plaintext to its computer.
        try await signIn("u2")
        XCTAssertTrue(try keyring.pinnedAgentKeys().isEmpty)
        XCTAssertTrue(try queue.allEntries(userId: "u2").isEmpty)
        guard case .blocked(.otherAccount) = keyring.access(agentId: agent) else {
            return XCTFail("the computer of another account must stay blocked")
        }
        await sessionManager.userLogout()

        try await signIn(user)
        guard case .secure(let deviceKeyNow, let agentKeyNow) = keyring.access(agentId: agent) else {
            return XCTFail("the computer must still be encrypted")
        }
        XCTAssertEqual(agentKeyNow, agentKey)
        // The computer knows this device by its key: a new one is not enrolled there.
        XCTAssertEqual(deviceKeyNow.publicKey, deviceKey.publicKey)
        XCTAssertEqual(try queue.allEntries(userId: user).map(\.request_id), ["r-1"])
    }

    /// The relay sends the close code and the 401. Neither is a reason to
    /// delete a key: a lost key costs a new pairing at each computer.
    func testARejectedTokenOrARemovedAccountKeepsTheKeys() async throws {
        for reason in [InvalidationReason.tokenRejected, .accountRemoved] {
            makeSession()
            try makeKeys()

            await sessionManager.invalidateUserSession(reason)

            let state = await sessionManager.currentAuthState
            XCTAssertEqual(state, .unauthenticated)
            try assertKeys(exist: true)
        }
    }

    /// The notification name cache (session titles, computer names) goes at a
    /// sign-out; a rejected token keeps it. The computers that the enrolment
    /// prompt named go only with the keys.
    func testASignOutDeletesTheNotificationNamesAndOnlyAnAccountDeletionDeletesThePromptNames() async throws {
        let folder = FileManager.default.temporaryDirectory
            .appendingPathComponent("NotificationCache-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let files = NotificationNameCacheFiles(folder: folder)
        let sessionManager = SessionManager(
            tokenStore: TokenStore(keychain: InMemoryKeychainStore()),
            userIdentityStore: identity,
            preferencesStore: SessionHarness.isolatedPreferencesStore(),
            connectionStore: ConnectionStore(keychain: InMemoryKeychainStore()),
            secureChannelKeys: keyring,
            notificationNameCache: files
        )
        try makeKeys()
        try keyring.addEnrolmentAsked(["A2"], userId: user)
        try files.write(NotificationNameCache(agents: [agent: "Studio Mac"]), userId: user, onlyIf: { true })

        await sessionManager.invalidateUserSession(.tokenRejected)
        XCTAssertEqual(try keyring.enrolmentAskedAgents(userId: user), ["A2"])
        XCTAssertEqual(files.read(userId: user)?.agents, [agent: "Studio Mac"])

        await sessionManager.userLogout()
        XCTAssertEqual(try keyring.enrolmentAskedAgents(userId: user), ["A2"])
        XCTAssertNil(files.read(userId: user))

        await sessionManager.logoutDeletedAccount(userId: user)
        XCTAssertEqual(try keyring.enrolmentAskedAgents(userId: user), [])
    }

    /// After the server accepts an account deletion, the relay can close the
    /// user socket with 4010 before the app logs out. The identity is gone
    /// then, so the logout gets the user ID that was read before the request.
    func testAnAccountDeletionDeletesTheKeysAlsoWhenTheCloseCodeCameFirst() async throws {
        try makeKeys()

        await sessionManager.invalidateUserSession(.accountRemoved)
        XCTAssertNil(identity.getUserId())
        try assertKeys(exist: true)
        await sessionManager.logoutDeletedAccount(userId: user)

        try assertKeys(exist: false)
    }
}
