import Foundation
import os

/// The secure channel keys of this install: one device key for each signed-in
/// account, the agent public keys pinned for that account, and next to each
/// pin the approval ticket that this device holds for that agent, if any.
///
/// The keychain must use `afterFirstUnlockThisDeviceOnly` so no backup holds the
/// keys; `init` refuses any other class.
///
/// A lost key costs the user a new pairing at each computer, so this store never
/// deletes or replaces a key by itself. A read that fails (for example before
/// the first unlock) throws `unreadable`: "cannot read" is never "no key".
struct SecureChannelKeyStore: Sendable {
    static let service = "mobaide_secure_channel"

    enum StoreError: Error, Equatable {
        /// The keychain is not "this device only".
        case wrongAccessibility
        /// The keychain cannot answer now, or it holds a value that is not valid.
        case unreadable
        /// The keychain did not keep the new value.
        case notSaved
        /// A different key is already pinned for this agent.
        case differentKeyPinned
    }

    private let keychain: any KeychainStoring

    // Serializes each read-then-write sequence. One lock for the process: two
    // stores share the same keychain items.
    private static let lock = OSAllocatedUnfairLock()

    static func makeKeychain() -> SecItemKeychainStore {
        SecItemKeychainStore(service: service, accessibility: .afterFirstUnlockThisDeviceOnly)
    }

    init(keychain: any KeychainStoring) throws {
        guard keychain.accessibility == .afterFirstUnlockThisDeviceOnly else {
            throw StoreError.wrongAccessibility
        }
        self.keychain = keychain
    }

    func deviceKey(userId: String) throws -> X25519KeyPair? {
        guard let stored = try read(Self.deviceKeyName(userId)) else { return nil }
        guard let key = try? X25519KeyPair(privateKey: stored) else { throw StoreError.unreadable }
        return key
    }

    /// The new key is added with a call that cannot touch an existing item,
    /// and then read back: the keychain reports no reason for a failed write.
    func getOrCreateDeviceKey(userId: String) throws -> X25519KeyPair {
        try Self.lock.withLock {
            if let existing = try deviceKey(userId: userId) {
                return existing
            }
            let fresh = X25519KeyPair()
            let name = Self.deviceKeyName(userId)
            guard keychain.add(fresh.privateKeyBytes, forKey: name),
                  keychain.read(forKey: name) == .found(fresh.privateKeyBytes)
            else { throw StoreError.notSaved }
            return fresh
        }
    }

    func pinnedAgentKey(userId: String, agentId: String) throws -> Data? {
        try pinnedAgentKeys(userId: userId)[agentId]
    }

    /// Pins the key of a newly paired agent. Throws `differentKeyPinned` when
    /// a different key is already pinned for it: only
    /// `replacePinnedAgentKey` changes a pin.
    func pinAgentKey(_ publicKey: Data, userId: String, agentId: String) throws {
        try checkPublicKey(publicKey)
        try Self.lock.withLock {
            var keys = try pinnedAgentKeys(userId: userId)
            if let pinned = keys[agentId] {
                guard pinned == publicKey else { throw StoreError.differentKeyPinned }
                return
            }
            keys[agentId] = Data(publicKey)
            try save(keys, userId: userId)
        }
    }

    /// Call only after the user confirmed that they pair this computer again.
    /// A ticket was made for the key that was pinned: it goes before a
    /// different key is pinned.
    func replacePinnedAgentKey(_ publicKey: Data, userId: String, agentId: String) throws {
        try checkPublicKey(publicKey)
        try Self.lock.withLock {
            var keys = try pinnedAgentKeys(userId: userId)
            if keys[agentId] != publicKey {
                try dropApprovalTicket(userId: userId, agentId: agentId)
            }
            keys[agentId] = Data(publicKey)
            try save(keys, userId: userId)
        }
    }

    func unpinAgentKey(userId: String, agentId: String) throws {
        try Self.lock.withLock {
            try dropApprovalTicket(userId: userId, agentId: agentId)
            var keys = try pinnedAgentKeys(userId: userId)
            guard keys.removeValue(forKey: agentId) != nil else { return }
            try save(keys, userId: userId)
        }
    }

    // MARK: - Approval tickets

    /// The approval tickets that one account holds, by agent ID. A stored
    /// value that is not valid reads as no ticket, and the next write replaces
    /// it: a ticket is never a reason to block the keys. Only a keychain that
    /// cannot answer throws.
    func approvalTickets(userId: String) throws -> [String: HeldApprovalTicket] {
        guard let stored = try read(Self.approvalTicketsName(userId)) else { return [:] }
        return (try? JSONDecoder().decode([String: HeldApprovalTicket].self, from: stored)) ?? [:]
    }

    /// Keeps a ticket for an agent whose key is pinned. A ticket lives only
    /// next to its pin: with no pin, nothing is stored.
    func storeApprovalTicket(_ ticket: HeldApprovalTicket, userId: String, agentId: String) throws {
        try Self.lock.withLock {
            guard try pinnedAgentKeys(userId: userId)[agentId] != nil else { throw StoreError.notSaved }
            var tickets = try approvalTickets(userId: userId)
            tickets[agentId] = ticket
            try save(tickets, as: Self.approvalTicketsName(userId))
        }
    }

    /// Deletes the ticket of one agent. With `ticket`, only that ticket goes:
    /// a newer one of a later approval stays.
    func removeApprovalTicket(userId: String, agentId: String, matching ticket: String? = nil) throws {
        try Self.lock.withLock {
            try dropApprovalTicket(userId: userId, agentId: agentId, matching: ticket)
        }
    }

    /// Call with the lock held.
    private func dropApprovalTicket(userId: String, agentId: String, matching ticket: String? = nil) throws {
        var tickets = try approvalTickets(userId: userId)
        guard let held = tickets[agentId], ticket == nil || held.ticket == ticket else { return }
        tickets[agentId] = nil
        try save(tickets, as: Self.approvalTicketsName(userId))
    }

    // MARK: - Enrolment prompt

    /// The agents that the enrolment prompt named for one account. Throws
    /// `unreadable` also for a stored value that is not valid: no prompt then.
    func enrolmentAsked(userId: String) throws -> Set<String> {
        guard let stored = try read(Self.enrolmentAskedName(userId)) else { return [] }
        guard let agentIds = try? JSONDecoder().decode([String].self, from: stored) else {
            throw StoreError.unreadable
        }
        return Set(agentIds)
    }

    func addEnrolmentAsked(_ agentIds: Set<String>, userId: String) throws {
        try Self.lock.withLock {
            let asked = try enrolmentAsked(userId: userId)
            let merged = asked.union(agentIds)
            guard merged != asked else { return }
            try save(merged.sorted(), as: Self.enrolmentAskedName(userId))
        }
    }

    func enrolmentAskedDeleted(userId: String) -> Bool {
        keychain.read(forKey: Self.enrolmentAskedName(userId)) == .notFound
    }

    /// Deletes the device key and every pinned agent key of one account, and
    /// with them its approval tickets, its order queue, its marks of
    /// approvals on the way, its reasons of refused approvals and the agents
    /// that its enrolment prompt named.
    func deleteAccount(userId: String) {
        Self.lock.withLock {
            keychain.removeValue(forKey: Self.deviceKeyName(userId))
            keychain.removeValue(forKey: Self.agentKeysName(userId))
            keychain.removeValue(forKey: Self.approvalTicketsName(userId))
            keychain.removeValue(forKey: Self.enrolmentAskedName(userId))
            keychain.removeValue(forKey: SecureOrderQueue.queueItem(userId))
            keychain.removeValue(forKey: SecureOrderQueue.marksItem(userId))
            keychain.removeValue(forKey: SecureOrderQueue.refusalsItem(userId))
        }
    }

    /// True when no item of the account's order state is left.
    func orderStateDeleted(userId: String) -> Bool {
        keychain.read(forKey: SecureOrderQueue.queueItem(userId)) == .notFound
            && keychain.read(forKey: SecureOrderQueue.marksItem(userId)) == .notFound
            && keychain.read(forKey: SecureOrderQueue.refusalsItem(userId)) == .notFound
    }

    private func checkPublicKey(_ publicKey: Data) throws {
        guard publicKey.count == Noise.dhLength else {
            throw SecureChannelArgumentError("an X25519 public key has 32 bytes")
        }
    }

    private func read(_ name: String) throws -> Data? {
        switch keychain.read(forKey: name) {
        case .found(let data): return data
        case .notFound: return nil
        case .unavailable: throw StoreError.unreadable
        }
    }

    // One item holds all pinned keys of an account, because the keychain
    // facade cannot list its items.
    func pinnedAgentKeys(userId: String) throws -> [String: Data] {
        guard let stored = try read(Self.agentKeysName(userId)) else { return [:] }
        guard let keys = try? JSONDecoder().decode([String: Data].self, from: stored),
              keys.values.allSatisfy({ $0.count == Noise.dhLength })
        else { throw StoreError.unreadable }
        return keys
    }

    private func save(_ keys: [String: Data], userId: String) throws {
        try save(keys, as: Self.agentKeysName(userId))
    }

    private func save<T: Encodable>(_ value: T, as name: String) throws {
        let encoded = try JSONEncoder().encode(value)
        guard keychain.update(encoded, forKey: name), keychain.read(forKey: name) == .found(encoded) else {
            throw StoreError.notSaved
        }
    }

    private static func deviceKeyName(_ userId: String) -> String { "device_key:\(userId)" }
    private static func agentKeysName(_ userId: String) -> String { "agent_keys:\(userId)" }
    private static func approvalTicketsName(_ userId: String) -> String { "approval_tickets:\(userId)" }
    private static func enrolmentAskedName(_ userId: String) -> String { "enrolment_asked:\(userId)" }
}
