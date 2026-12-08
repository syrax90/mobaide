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
}

/// The per-account state of device management that is not secret: the order
/// queue, and the agents whose approval is on the way (agent ID to the name of
/// the approving device). Both live in the keychain items of the secure
/// channel, next to the pins, and an explicit sign-out deletes them with the
/// keys (`SecureChannelKeyStore.deleteAccount`).
///
/// A read that fails throws `unreadable`, as for the keys: no order goes out
/// and no approval is made while the store cannot be read.
final class SecureOrderQueue: Sendable {
    static let maxEntries = 200
    static let maxAge: TimeInterval = 30 * 24 * 60 * 60

    private let keychain: any KeychainStoring
    private let now: @Sendable () -> Date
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

    // MARK: - Orders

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
            try save(entries, as: Self.queueItem(userId))
        }
    }

    func remove(requestId: String, userId: String) throws {
        try Self.lock.withLock {
            let entries = try live(userId: userId)
            let kept = entries.filter { $0.request_id != requestId }
            guard kept.count != entries.count else { return }
            try save(kept, as: Self.queueItem(userId))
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
            try? save(kept, as: Self.queueItem(userId))
        }
        return kept
    }

    // MARK: - Approval on the way

    func approvalMarks(userId: String) throws -> [String: String] {
        try Self.lock.withLock { try decode(from: Self.marksItem(userId)) ?? [:] }
    }

    func setApprovalMark(agentId: String, approvedBy: String, userId: String) throws {
        try Self.lock.withLock {
            var marks: [String: String] = try decode(from: Self.marksItem(userId)) ?? [:]
            guard marks[agentId] != approvedBy else { return }
            marks[agentId] = approvedBy
            try save(marks, as: Self.marksItem(userId))
        }
    }

    func clearApprovalMark(agentId: String, userId: String) throws {
        try Self.lock.withLock {
            var marks: [String: String] = try decode(from: Self.marksItem(userId)) ?? [:]
            guard marks.removeValue(forKey: agentId) != nil else { return }
            try save(marks, as: Self.marksItem(userId))
        }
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
