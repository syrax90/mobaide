import CryptoKit
import Foundation
import os

/// What this device may open to one agent.
enum SecureChannelAccess: Sendable {
    /// No account on this device has a pinned key for the agent: the
    /// proto-v7 plaintext routes.
    case plaintext
    /// The signed-in account has a pinned key: secure connections only.
    case secure(deviceKey: X25519KeyPair, agentKey: Data)
    /// No connection and no call at all.
    case blocked(SecureChannelBlock)
}

enum SecureChannelBlock: Sendable, Equatable {
    case keysUnreadable
    /// No signed-in account, or a user ID that is not valid.
    case signedOut
    /// The device enrols with this agent now: that connection comes first.
    case enrolling
    /// Another account on this device has a pinned key for the agent.
    case otherAccount
    case invalidAgent
}

/// The part of the key store that the session lifecycle owns.
protocol SecureChannelAccountKeys: Sendable {
    /// False when the key store cannot be read. Never makes a key over one
    /// that it cannot read.
    @discardableResult
    func ensureDeviceKey(userId: String) -> Bool
    func deleteAccount(userId: String)
}

/// The secure channel keys of this device, as the signed-in account sees them.
///
/// Rules that hold for every answer:
/// - Fail closed. A store that cannot be read, no signed-in account, a user
///   ID or an agent ID that is not valid, or a deletion that is not finished
///   blocks. None of them is ever read as "no pinned key", which would select
///   the plaintext routes.
/// - The plaintext decision is for the device, not for the account. Pins are
///   stored for each account, and one more item lists which accounts hold a
///   pin for each agent ID. The relay chooses the user ID in its sign-in
///   answer, so a pin of any account on this device forbids plaintext to that
///   agent. The list is written before a pin and cleared after one, so a
///   failed write can only block.
/// - Only `ensureDeviceKey` (sign-in and app start) makes a device key.
/// - `deleteAccount` is checked. When a delete does not hold, a marker
///   stays, and the delete is finished before any key is made or used again.
/// - What was read for the signed-in account stays in memory, so a decision
///   costs no keychain read. Only a complete, successful read is kept. Every
///   write of this key ring drops it. A keychain item of this class cannot
///   become unreadable while the process runs; `forgetCachedKeys` is for the
///   "Try again" action and for tests.
final class SecureChannelKeyring: SecureChannelAccountKeys, Sendable {
    static let pinOwnersItem = "pinned_agents"
    static let pendingDeletionsItem = "delete_pending"

    private let store: SecureChannelKeyStore?
    private let keychain: any KeychainStoring
    private let userIdentityStore: UserIdentityStore
    private let enrolling = OSAllocatedUnfairLock(initialState: Set<String>())

    /// Everything that a decision for one account needs, from one read.
    private struct Snapshot: Sendable {
        let userId: String
        let pins: [String: Data]
        let deviceKey: X25519KeyPair?
        let owners: [String: [String]]
    }

    private struct Cache: Sendable {
        var snapshot: Snapshot?
        // A read that started before a write must not be kept after it.
        var generation = 0
    }

    private let cache = OSAllocatedUnfairLock(initialState: Cache())
    // Serializes each read-then-write of the two list items. Taken before the
    // key store's own lock, never after it.
    private static let lock = OSAllocatedUnfairLock()

    init(
        keychain: any KeychainStoring = SecureChannelKeyStore.makeKeychain(),
        userIdentityStore: UserIdentityStore
    ) {
        store = try? SecureChannelKeyStore(keychain: keychain)
        self.keychain = keychain
        self.userIdentityStore = userIdentityStore
        finishPendingDeletions()
    }

    /// The signed-in account, when its ID is valid.
    var userId: String? {
        userIdentityStore.getUserId().flatMap { WireID.isValidUserId($0) ? $0 : nil }
    }

    func access(agentId: String) -> SecureChannelAccess {
        guard WireID.isValidAgentId(agentId) else { return .blocked(.invalidAgent) }
        guard let userId else { return .blocked(.signedOut) }
        if enrolling.withLock({ $0.contains(agentId) }) { return .blocked(.enrolling) }
        guard let (snapshot, isFresh) = try? snapshot(of: userId) else { return .blocked(.keysUnreadable) }
        let access: SecureChannelAccess
        if let agentKey = snapshot.pins[agentId] {
            guard let deviceKey = snapshot.deviceKey else { return .blocked(.keysUnreadable) }
            access = .secure(deviceKey: deviceKey, agentKey: agentKey)
        } else if snapshot.owners[agentId, default: []].contains(where: { $0 != userId }) {
            access = .blocked(.otherAccount)
        } else {
            access = .plaintext
        }
        // A sign-out clears the account before it deletes the keys. So when
        // the account is still the same after a read of the keychain, that
        // read did not see a store that a sign-out had already emptied.
        if isFresh, self.userId != userId { return .blocked(.signedOut) }
        return access
    }

    /// Drops what was read. The next decision reads the keychain again.
    func forgetCachedKeys() {
        cache.withLock { cache in
            cache.snapshot = nil
            cache.generation += 1
        }
    }

    private func snapshot(of userId: String) throws -> (Snapshot, isFresh: Bool) {
        let (cached, generation) = cache.withLock { ($0.snapshot, $0.generation) }
        if let cached, cached.userId == userId { return (cached, false) }
        guard let store, finishPendingDeletions() else { throw SecureChannelKeyStore.StoreError.unreadable }
        let fresh = Snapshot(
            userId: userId,
            pins: try store.pinnedAgentKeys(userId: userId),
            deviceKey: try store.deviceKey(userId: userId),
            owners: try pinOwners()
        )
        cache.withLock { cache in
            if cache.generation == generation {
                cache.snapshot = fresh
            }
        }
        return (fresh, true)
    }

    /// The pinned agent keys of the signed-in account, by agent ID.
    func pinnedAgentKeys() throws -> [String: Data] {
        guard let userId else { return [:] }
        return try snapshot(of: userId).0.pins
    }

    /// The agents for which only another account on this device holds a pin.
    func agentsPinnedByOtherAccounts() throws -> Set<String> {
        guard let userId else { return [] }
        let owners = try snapshot(of: userId).0.owners
        return Set(owners.filter { !$0.value.contains(userId) && !$0.value.isEmpty }.keys)
    }

    /// The keys that any account on this device has pinned for one agent, the
    /// key of `userId` first. A pairing that brings a different key than one
    /// of these needs the user's confirmation, whichever account holds it.
    func pinnedAgentKeysOfAllAccounts(agentId: String, first userId: String) throws -> [Data] {
        guard let store, WireID.isValidAgentId(agentId), finishPendingDeletions() else {
            throw SecureChannelKeyStore.StoreError.unreadable
        }
        var owners = try pinOwners()[agentId, default: []].filter { $0 != userId }
        owners.insert(userId, at: 0)
        return try owners.compactMap { try store.pinnedAgentKey(userId: $0, agentId: agentId) }
    }

    /// The device key of an account, read only. nil when the account has none.
    func existingDeviceKey(userId: String) throws -> X25519KeyPair? {
        guard let store, WireID.isValidUserId(userId), finishPendingDeletions() else {
            throw SecureChannelKeyStore.StoreError.unreadable
        }
        return try store.deviceKey(userId: userId)
    }

    func pinnedAgentKey(userId: String, agentId: String) throws -> Data? {
        guard let store, WireID.isValidUserId(userId), finishPendingDeletions() else {
            throw SecureChannelKeyStore.StoreError.unreadable
        }
        guard WireID.isValidAgentId(agentId) else { return nil }
        return try store.pinnedAgentKey(userId: userId, agentId: agentId)
    }

    /// `replacing` is true only after the user confirmed a new key for this agent.
    func pinAgentKey(_ agentKey: Data, userId: String, agentId: String, replacing: Bool) throws {
        guard WireID.isValidAgentId(agentId), WireID.isValidUserId(userId) else {
            throw SecureChannelArgumentError("the agent ID or the user ID is not valid")
        }
        guard let store, finishPendingDeletions() else { throw SecureChannelKeyStore.StoreError.unreadable }
        defer { forgetCachedKeys() }
        try Self.lock.withLock {
            var owners = try pinOwners()
            let wasListed = owners[agentId, default: []].contains(userId)
            if !wasListed {
                owners[agentId, default: []].append(userId)
                try save(owners, as: Self.pinOwnersItem)
            }
            do {
                if replacing {
                    try store.replacePinnedAgentKey(agentKey, userId: userId, agentId: agentId)
                } else {
                    try store.pinAgentKey(agentKey, userId: userId, agentId: agentId)
                }
            } catch {
                if !wasListed, (try? store.pinnedAgentKey(userId: userId, agentId: agentId)) == .some(nil) {
                    owners[agentId]?.removeAll { $0 == userId }
                    try? save(owners.filter { !$0.value.isEmpty }, as: Self.pinOwnersItem)
                }
                throw error
            }
        }
    }

    /// While an agent is in this set, `access` blocks every other connection to it.
    func beginEnrolment(agentId: String) {
        enrolling.withLock { _ = $0.insert(agentId) }
    }

    func endEnrolment(agentId: String) {
        enrolling.withLock { _ = $0.remove(agentId) }
    }

    // MARK: - SecureChannelAccountKeys

    @discardableResult
    func ensureDeviceKey(userId: String) -> Bool {
        guard let store, WireID.isValidUserId(userId), finishPendingDeletions() else { return false }
        defer { forgetCachedKeys() }
        return (try? store.getOrCreateDeviceKey(userId: userId)) != nil
    }

    /// Deletes the device key and the pins of one account. Called only for a
    /// sign-out or an account deletion that the user asked for on this device.
    func deleteAccount(userId: String) {
        defer { forgetCachedKeys() }
        Self.lock.withLock {
            var pending = (try? names(in: Self.pendingDeletionsItem)) ?? []
            if !pending.contains(userId) {
                pending.append(userId)
                try? save(pending, as: Self.pendingDeletionsItem)
            }
            _ = deleteChecked(userId: userId)
        }
    }

    /// True when no deletion waits. Runs at start and before each use of a key.
    @discardableResult
    func finishPendingDeletions() -> Bool {
        // The common case takes no lock: one read that finds no marker.
        if let pending = try? names(in: Self.pendingDeletionsItem), pending.isEmpty { return true }
        defer { forgetCachedKeys() }
        return Self.lock.withLock {
            guard let pending = try? names(in: Self.pendingDeletionsItem) else { return false }
            return pending.reduce(true) { done, userId in deleteChecked(userId: userId) && done }
        }
    }

    /// Deletes, then reads back. The marker of the account goes only after
    /// the read shows that nothing is left. Call with the lock held.
    private func deleteChecked(userId: String) -> Bool {
        guard let store else { return false }
        store.deleteAccount(userId: userId)
        do {
            guard try store.deviceKey(userId: userId) == nil,
                  try store.pinnedAgentKeys(userId: userId).isEmpty,
                  store.orderStateDeleted(userId: userId)
            else { return false }
            let owners = try pinOwners()
            let remaining = owners.mapValues { $0.filter { $0 != userId } }.filter { !$0.value.isEmpty }
            if remaining != owners {
                try save(remaining, as: Self.pinOwnersItem)
            }
            try save(try names(in: Self.pendingDeletionsItem).filter { $0 != userId }, as: Self.pendingDeletionsItem)
            return true
        } catch {
            return false
        }
    }

    // MARK: - List items

    private func pinOwners() throws -> [String: [String]] {
        try decode([String: [String]].self, from: Self.pinOwnersItem) ?? [:]
    }

    private func names(in item: String) throws -> [String] {
        try decode([String].self, from: item) ?? []
    }

    private func decode<T: Decodable>(_ type: T.Type, from item: String) throws -> T? {
        switch keychain.read(forKey: item) {
        case .notFound:
            return nil
        case .unavailable:
            throw SecureChannelKeyStore.StoreError.unreadable
        case .found(let data):
            guard let value = try? JSONDecoder().decode(T.self, from: data) else {
                throw SecureChannelKeyStore.StoreError.unreadable
            }
            return value
        }
    }

    private func save<T: Encodable>(_ value: T, as item: String) throws {
        let encoded = try JSONEncoder().encode(value)
        guard keychain.update(encoded, forKey: item), keychain.read(forKey: item) == .found(encoded) else {
            throw SecureChannelKeyStore.StoreError.notSaved
        }
    }

    /// SHA-256 of the 32 key bytes: 64 lowercase hex characters in 16 groups
    /// of four. `mobaide-agent key` prints the same text.
    static func fingerprint(of publicKey: Data) -> String {
        let hex = SHA256.hash(data: publicKey).map { String(format: "%02x", $0) }.joined()
        var groups: [Substring] = []
        var rest = Substring(hex)
        while !rest.isEmpty {
            groups.append(rest.prefix(4))
            rest = rest.dropFirst(4)
        }
        return groups.joined(separator: " ")
    }
}
