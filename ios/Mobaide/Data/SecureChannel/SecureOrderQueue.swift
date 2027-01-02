import Foundation
import os

/// One order that did not reach its agent yet (PROTOCOL.md, "Secure channel
/// order queue"). The request ID stays with the entry: a repeat that the agent
/// already ran gets `409 duplicate_request`, and the entry goes away.
struct SecureQueuedOrder: Codable, Equatable, Sendable {
    let agent_id: String
    let path: String
    /// The JSON body, as it goes on the wire.
    let body: Data
    let request_id: String
    let created_at: Date
    /// The name of the device that the order adds or removes, for the list of
    /// waiting orders. Kept on this device only; an older entry has none.
    var device_name: String? = nil
}

/// The per-account state of device management that is not secret: the order
/// queue, the agents whose approval is on the way (agent ID to the name of
/// the approving device), and the agents that refused an approval ticket
/// (agent ID to the reason code). All live in the keychain items of the secure
/// channel, next to the pins, and an account deletion deletes them with the
/// keys (`SecureChannelKeyStore.deleteAccount`). A sign-out keeps both.
///
/// A read that fails throws `unreadable`, as for the keys: no order goes out
/// and no approval is made while the store cannot be read.
final class SecureOrderQueue: Sendable {
    static let maxEntries = 200
    static let maxAge: TimeInterval = 30 * 24 * 60 * 60

    private let keychain: any KeychainStoring
    private let now: @Sendable () -> Date
    private let changes = Broadcaster<Void>()
    // One lock for the process: every read-then-write of these items.
    private static let lock = OSAllocatedUnfairLock()

    init(
        keychain: any KeychainStoring = SecureChannelKeyStore.makeKeychain(),
        now: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.keychain = keychain
        self.now = now
    }

    static func queueItem(_ userId: String) -> String { "order_queue:\(userId)" }
    static func marksItem(_ userId: String) -> String { "approval_marks:\(userId)" }
    static func refusalsItem(_ userId: String) -> String { "approval_refusals:\(userId)" }

    // MARK: - Orders

    /// A value after each write of an order queue: an entry came or went.
    func queueChanges() -> AsyncStream<Void> {
        changes.subscribe(replayLatest: false)
    }

    /// Every entry of the account, in queue order.
    func allEntries(userId: String) throws -> [SecureQueuedOrder] {
        try Self.lock.withLock { try live(userId: userId) }
    }

    /// The entries of one agent, oldest first.
    func entries(userId: String, agentId: String) throws -> [SecureQueuedOrder] {
        try Self.lock.withLock { try live(userId: userId).filter { $0.agent_id == agentId } }
    }

    func agentsWithEntries(userId: String) throws -> Set<String> {
        try Self.lock.withLock { Set(try live(userId: userId).map(\.agent_id)) }
    }

    /// The queue holds `maxEntries` already: the new order is not kept.
    struct Full: Error, Equatable {}

    /// Adds an entry at the end. A full queue keeps no new entry and drops
    /// none of the old ones: it throws `Full`.
    func append(_ order: SecureQueuedOrder, userId: String) throws {
        try Self.lock.withLock {
            var entries = try live(userId: userId)
            guard entries.count < Self.maxEntries else { throw Full() }
            entries.append(order)
            try saveQueue(entries, userId: userId)
        }
    }

    func remove(requestId: String, userId: String) throws {
        try Self.lock.withLock {
            let entries = try live(userId: userId)
            let kept = entries.filter { $0.request_id != requestId }
            guard kept.count != entries.count else { return }
            try saveQueue(kept, userId: userId)
        }
    }

    func contains(requestId: String, userId: String) throws -> Bool {
        try Self.lock.withLock { try live(userId: userId).contains { $0.request_id == requestId } }
    }

    /// The stored entries without the ones older than `maxAge`.
    private func live(userId: String) throws -> [SecureQueuedOrder] {
        let entries: [SecureQueuedOrder] = try decode(from: Self.queueItem(userId)) ?? []
        let oldest = now().addingTimeInterval(-Self.maxAge)
        let kept = entries.filter { $0.created_at >= oldest }
        if kept.count != entries.count {
            try? saveQueue(kept, userId: userId)
        }
        return kept
    }

    private func saveQueue(_ entries: [SecureQueuedOrder], userId: String) throws {
        try save(entries, as: Self.queueItem(userId))
        changes.emit(())
    }

    // MARK: - Approval on the way

    func approvalMarks(userId: String) throws -> [String: String] {
        try Self.lock.withLock { try decode(from: Self.marksItem(userId)) ?? [:] }
    }

    func setApprovalMark(agentId: String, approvedBy: String, userId: String) throws {
        try Self.lock.withLock { try set(approvedBy, for: agentId, in: Self.marksItem(userId)) }
    }

    func clearApprovalMark(agentId: String, userId: String) throws {
        try Self.lock.withLock { try clear(agentId, in: Self.marksItem(userId)) }
    }

    // MARK: - Approval refused

    /// Agent ID to the reason code of the open result `approval_refused`.
    /// Only the code is stored, never the ticket.
    func approvalRefusals(userId: String) throws -> [String: String] {
        try Self.lock.withLock { try decode(from: Self.refusalsItem(userId)) ?? [:] }
    }

    func setApprovalRefusal(agentId: String, reason: String, userId: String) throws {
        try Self.lock.withLock { try set(reason, for: agentId, in: Self.refusalsItem(userId)) }
    }

    func clearApprovalRefusal(agentId: String, userId: String) throws {
        try Self.lock.withLock { try clear(agentId, in: Self.refusalsItem(userId)) }
    }

    /// Call with the lock held.
    private func set(_ value: String, for agentId: String, in item: String) throws {
        var values: [String: String] = try decode(from: item) ?? [:]
        guard values[agentId] != value else { return }
        values[agentId] = value
        try save(values, as: item)
    }

    /// Call with the lock held.
    private func clear(_ agentId: String, in item: String) throws {
        var values: [String: String] = try decode(from: item) ?? [:]
        guard values.removeValue(forKey: agentId) != nil else { return }
        try save(values, as: item)
    }

    // MARK: - Items

    private func decode<T: Decodable>(from item: String) throws -> T? {
        switch keychain.read(forKey: item) {
        case .notFound:
            return nil
        case .unavailable:
            throw SecureChannelKeyStore.StoreError.unreadable
        case .found(let data):
            guard let value = try? Self.decoder.decode(T.self, from: data) else {
                throw SecureChannelKeyStore.StoreError.unreadable
            }
            return value
        }
    }

    private func save<T: Encodable>(_ value: T, as item: String) throws {
        let encoded = try Self.encoder.encode(value)
        guard keychain.update(encoded, forKey: item), keychain.read(forKey: item) == .found(encoded) else {
            throw SecureChannelKeyStore.StoreError.notSaved
        }
    }

    private static let encoder: JSONEncoder = {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .secondsSince1970
        return encoder
    }()

    private static let decoder: JSONDecoder = {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .secondsSince1970
        return decoder
    }()
}
