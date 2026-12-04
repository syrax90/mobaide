import XCTest
@testable import Mobaide

/// Which teardown deletes the secure channel keys of an account: only a
/// sign-out or an account deletion that the user asked for on this device.
final class SessionManagerSecureChannelKeysTests: XCTestCase {
    private let user = "u1"
    private let agent = "A1"
    private var identity: UserIdentityStore!
    private var keyring: SecureChannelKeyring!
    private var sessionManager: SessionManager!

    override func setUp() {
        super.setUp()
        makeSession()
    }

    private func makeSession() {
        identity = UserIdentityStore(keychain: InMemoryKeychainStore())
        identity.saveUserSession(accessToken: "token", email: "user@test.local", userId: user, role: "user")
        keyring = SecureChannelKeyring(
            keychain: InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly),
            userIdentityStore: identity
        )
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

    func testASignInMakesTheDeviceKeyAndAnExplicitSignOutDeletesTheKeys() async throws {
        await sessionManager.userLogout()
        let identity = try XCTUnwrap(self.identity)
        await sessionManager.markUserLoggedIn(userId: "u1") {
            identity.saveUserSession(accessToken: "token", email: "user@test.local", userId: "u1", role: "user")
        }
        XCTAssertNotNil(try keyring.existingDeviceKey(userId: user))
        try makeKeys()

        await sessionManager.userLogout()

        try assertKeys(exist: false)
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

    /// After the server accepts an account deletion, the relay can close the
    /// user socket with 4010 before the app logs out. The identity is gone
    /// then, so the logout gets the user ID that was read before the request.
    func testAnAccountDeletionDeletesTheKeysAlsoWhenTheCloseCodeCameFirst() async throws {
        try makeKeys()

        await sessionManager.invalidateUserSession(.accountRemoved)
        XCTAssertNil(identity.getUserId())
        try assertKeys(exist: true)
        await sessionManager.userLogout(rememberedUserId: user)

        try assertKeys(exist: false)
    }
}
