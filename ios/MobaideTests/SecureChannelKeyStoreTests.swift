import XCTest
@testable import Mobaide

/// A keychain that takes a write without an error and keeps nothing.
private final class DroppingKeychainStore: KeychainStoring, @unchecked Sendable {
    let accessibility = KeychainAccessibility.afterFirstUnlockThisDeviceOnly

    func data(forKey key: String) -> Data? { nil }
    func set(_ data: Data, forKey key: String) {}
    func removeValue(forKey key: String) {}
    func removeAll() {}
    func read(forKey key: String) -> KeychainReadResult { .notFound }
    func add(_ data: Data, forKey key: String) -> Bool { true }
    func update(_ data: Data, forKey key: String) -> Bool { true }
}

/// A keychain before the first unlock after a restart. While `locked`, a read
/// cannot answer and an add or an update fails, but a delete still works: the
/// real keychain deletes an item that it cannot read.
private final class LockableKeychainStore: KeychainStoring, @unchecked Sendable {
    let accessibility = KeychainAccessibility.afterFirstUnlockThisDeviceOnly
    let items = InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly)
    private let lockedState = NSLock()
    private var isLocked = false

    var locked: Bool {
        get { lockedState.withLock { isLocked } }
        set { lockedState.withLock { isLocked = newValue } }
    }

    func data(forKey key: String) -> Data? { locked ? nil : items.data(forKey: key) }
    func set(_ data: Data, forKey key: String) {
        items.removeValue(forKey: key)
        if !locked { items.set(data, forKey: key) }
    }
    func removeValue(forKey key: String) { items.removeValue(forKey: key) }
    func removeAll() { items.removeAll() }
    func read(forKey key: String) -> KeychainReadResult { locked ? .unavailable : items.read(forKey: key) }
    func add(_ data: Data, forKey key: String) -> Bool { !locked && items.add(data, forKey: key) }
    func update(_ data: Data, forKey key: String) -> Bool { !locked && items.update(data, forKey: key) }
}

/// `SecureChannelKeyStore` keeps the keys of each account apart, never uses a
/// key that the keychain did not keep, and never deletes or replaces a key by
/// itself. Every key is made at run time.
final class SecureChannelKeyStoreTests: XCTestCase {
    // One ID starts with the other: the items of one account must not match the other's.
    private let user = "user-1"
    private let otherUser = "user-10"

    private func agentKey() -> Data { X25519KeyPair().publicKey }

    private func thisDeviceOnlyKeychain() -> InMemoryKeychainStore {
        InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly)
    }

    private func assertThrows(
        _ expected: SecureChannelKeyStore.StoreError,
        _ work: @autoclosure () throws -> Any?,
        line: UInt = #line
    ) {
        XCTAssertThrowsError(try work(), line: line) { error in
            XCTAssertEqual(error as? SecureChannelKeyStore.StoreError, expected, line: line)
        }
    }

    func testAKeychainThatABackupCanCarryIsRefused() {
        assertThrows(.wrongAccessibility, try SecureChannelKeyStore(keychain: InMemoryKeychainStore()))
        XCTAssertEqual(SecureChannelKeyStore.makeKeychain().accessibility, .afterFirstUnlockThisDeviceOnly)
    }

    func testNoKeyExistsBeforeOneIsAskedFor() throws {
        let keychain = thisDeviceOnlyKeychain()
        let store = try SecureChannelKeyStore(keychain: keychain)

        XCTAssertNil(try store.deviceKey(userId: user))
        XCTAssertNil(try store.pinnedAgentKey(userId: user, agentId: "agent-1"))
        XCTAssertTrue(keychain.allKeys.isEmpty)
    }

    func testDeviceKeyIsMadeOnceAndSurvivesANewStore() throws {
        let keychain = thisDeviceOnlyKeychain()
        let created = try SecureChannelKeyStore(keychain: keychain).getOrCreateDeviceKey(userId: user)

        let reopened = try SecureChannelKeyStore(keychain: keychain)

        XCTAssertEqual(try reopened.deviceKey(userId: user)?.privateKeyBytes, created.privateKeyBytes)
        XCTAssertEqual(try reopened.getOrCreateDeviceKey(userId: user).privateKeyBytes, created.privateKeyBytes)
        XCTAssertEqual(keychain.writeOrder.count, 1, "an existing device key must never be written again")
    }

    func testAKeyTheKeychainDidNotKeepIsNeverUsed() throws {
        let store = try SecureChannelKeyStore(keychain: DroppingKeychainStore())

        assertThrows(.notSaved, try store.getOrCreateDeviceKey(userId: user))
        assertThrows(.notSaved, try store.pinAgentKey(agentKey(), userId: user, agentId: "agent-1"))
    }

    func testKeysThatCannotBeReadAreNeverDeletedOrReplaced() throws {
        let keychain = LockableKeychainStore()
        let store = try SecureChannelKeyStore(keychain: keychain)
        let existing = try store.getOrCreateDeviceKey(userId: user)
        let pinned = agentKey()
        try store.pinAgentKey(pinned, userId: user, agentId: "agent-1")

        keychain.locked = true
        assertThrows(.unreadable, try store.deviceKey(userId: user))
        assertThrows(.unreadable, try store.getOrCreateDeviceKey(userId: user))
        assertThrows(.unreadable, try store.pinnedAgentKey(userId: user, agentId: "agent-1"))
        assertThrows(.unreadable, try store.pinAgentKey(agentKey(), userId: user, agentId: "agent-2"))
        assertThrows(.unreadable, try store.replacePinnedAgentKey(agentKey(), userId: user, agentId: "agent-1"))
        keychain.locked = false

        XCTAssertEqual(try store.deviceKey(userId: user)?.privateKeyBytes, existing.privateKeyBytes)
        XCTAssertEqual(try store.pinnedAgentKey(userId: user, agentId: "agent-1"), pinned)
    }

    func testAStoredValueThatIsNotValidIsAnErrorAndStays() throws {
        let keychain = thisDeviceOnlyKeychain()
        let store = try SecureChannelKeyStore(keychain: keychain)
        _ = try store.getOrCreateDeviceKey(userId: user)
        try store.pinAgentKey(agentKey(), userId: user, agentId: "agent-1")
        let broken = Data("not a key".utf8)
        let names = keychain.allKeys
        names.forEach { keychain.set(broken, forKey: $0) }

        assertThrows(.unreadable, try store.deviceKey(userId: user))
        assertThrows(.unreadable, try store.getOrCreateDeviceKey(userId: user))
        assertThrows(.unreadable, try store.pinAgentKey(agentKey(), userId: user, agentId: "agent-2"))
        XCTAssertTrue(names.allSatisfy { keychain.data(forKey: $0) == broken })
    }

    func testPinAgentKeyNeverReplacesADifferentKeyOnlyReplaceDoes() throws {
        let keychain = thisDeviceOnlyKeychain()
        let store = try SecureChannelKeyStore(keychain: keychain)
        let pinned = agentKey()
        let other = agentKey()
        try store.pinAgentKey(pinned, userId: user, agentId: "agent-1")

        try store.pinAgentKey(pinned, userId: user, agentId: "agent-1")
        assertThrows(.differentKeyPinned, try store.pinAgentKey(other, userId: user, agentId: "agent-1"))
        XCTAssertEqual(try store.pinnedAgentKey(userId: user, agentId: "agent-1"), pinned)

        try store.replacePinnedAgentKey(other, userId: user, agentId: "agent-1")
        let reopened = try SecureChannelKeyStore(keychain: keychain)
        XCTAssertEqual(try reopened.pinnedAgentKey(userId: user, agentId: "agent-1"), other)
    }

    func testPinnedAgentKeySurvivesANewStoreUntilItIsUnpinned() throws {
        let keychain = thisDeviceOnlyKeychain()
        let pinned = agentKey()
        let other = agentKey()
        let store = try SecureChannelKeyStore(keychain: keychain)
        try store.pinAgentKey(pinned, userId: user, agentId: "agent-1")
        try store.pinAgentKey(other, userId: user, agentId: "agent-2")

        let reopened = try SecureChannelKeyStore(keychain: keychain)
        XCTAssertEqual(try reopened.pinnedAgentKey(userId: user, agentId: "agent-1"), pinned)
        XCTAssertEqual(try reopened.pinnedAgentKey(userId: user, agentId: "agent-2"), other)

        try reopened.unpinAgentKey(userId: user, agentId: "agent-1")

        let afterUnpin = try SecureChannelKeyStore(keychain: keychain)
        XCTAssertNil(try afterUnpin.pinnedAgentKey(userId: user, agentId: "agent-1"))
        XCTAssertEqual(try afterUnpin.pinnedAgentKey(userId: user, agentId: "agent-2"), other)
    }

    func testEachAccountHasItsOwnDeviceKeyAndPinnedKeys() throws {
        let store = try SecureChannelKeyStore(keychain: thisDeviceOnlyKeychain())
        let mine = try store.getOrCreateDeviceKey(userId: user)
        try store.pinAgentKey(agentKey(), userId: user, agentId: "agent-1")

        XCTAssertNil(try store.deviceKey(userId: otherUser))
        XCTAssertNil(try store.pinnedAgentKey(userId: otherUser, agentId: "agent-1"))
        let theirs = try store.getOrCreateDeviceKey(userId: otherUser)
        XCTAssertNotEqual(theirs.privateKeyBytes, mine.privateKeyBytes)
        XCTAssertEqual(try store.deviceKey(userId: user)?.privateKeyBytes, mine.privateKeyBytes)
    }

    func testDeleteAccountRemovesTheKeysOfThatAccountOnly() throws {
        let keychain = thisDeviceOnlyKeychain()
        let store = try SecureChannelKeyStore(keychain: keychain)
        let theirDeviceKey = try store.getOrCreateDeviceKey(userId: otherUser)
        let theirPinnedKey = agentKey()
        try store.pinAgentKey(theirPinnedKey, userId: otherUser, agentId: "agent-1")
        let oldDeviceKey = try store.getOrCreateDeviceKey(userId: user)
        try store.pinAgentKey(agentKey(), userId: user, agentId: "agent-1")
        try store.pinAgentKey(agentKey(), userId: user, agentId: "agent-2")

        store.deleteAccount(userId: user)

        let reopened = try SecureChannelKeyStore(keychain: keychain)
        XCTAssertNil(try reopened.deviceKey(userId: user))
        XCTAssertNil(try reopened.pinnedAgentKey(userId: user, agentId: "agent-1"))
        XCTAssertNil(try reopened.pinnedAgentKey(userId: user, agentId: "agent-2"))
        XCTAssertEqual(try reopened.deviceKey(userId: otherUser)?.privateKeyBytes, theirDeviceKey.privateKeyBytes)
        XCTAssertEqual(try reopened.pinnedAgentKey(userId: otherUser, agentId: "agent-1"), theirPinnedKey)
        XCTAssertNotEqual(try reopened.getOrCreateDeviceKey(userId: user).privateKeyBytes, oldDeviceKey.privateKeyBytes)
    }
}
