import Foundation
import os

/// Deletes every notification name cache file. An explicit sign-out and an
/// account deletion call it; an expired session does not.
protocol NotificationNameCacheDeleting: Sendable {
    func deleteAll()
}

/// The cache files in the App Group container. One lock orders every write and
/// every deletion, and a write checks under it that its account is still the
/// signed-in one, so no write that began before a sign-out lands after it.
/// Without an App Group container nothing is read or written.
final class NotificationNameCacheFiles: NotificationNameCacheDeleting, @unchecked Sendable {
    private let folder: URL?
    private let lock = NSLock()

    init(folder: URL? = NotificationNameCacheLocation.folder()) {
        self.folder = folder
    }

    func read(userId: String) -> NotificationNameCache? {
        guard let folder, let url = NotificationNameCacheLocation.file(in: folder, userId: userId) else { return nil }
        return lock.withLock {
            guard let data = try? Data(contentsOf: url) else { return nil }
            return try? JSONDecoder().decode(NotificationNameCache.self, from: data)
        }
    }

    func write(_ cache: NotificationNameCache, userId: String, onlyIf stillSignedIn: () -> Bool) throws {
        guard let folder, let url = NotificationNameCacheLocation.file(in: folder, userId: userId) else { return }
        let data = try JSONEncoder().encode(cache)
        try lock.withLock {
            guard stillSignedIn() else { return }
            if !FileManager.default.fileExists(atPath: folder.path) {
                try FileManager.default.createDirectory(
                    at: folder,
                    withIntermediateDirectories: true,
                    attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication]
                )
                try Self.excludeFromBackup(folder)
            }
            try data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
            try Self.excludeFromBackup(url)
        }
    }

    func deleteAll() {
        guard let folder else { return }
        lock.withLock { try? FileManager.default.removeItem(at: folder) }
    }

    /// Deletes the files of every other account.
    func deleteAll(except userId: String) {
        guard let folder else { return }
        lock.withLock {
            guard let names = try? FileManager.default.contentsOfDirectory(atPath: folder.path) else { return }
            for name in names where NotificationNameCacheLocation.userId(ofFileNamed: name) != userId {
                try? FileManager.default.removeItem(at: folder.appendingPathComponent(name))
            }
        }
    }

    private static func excludeFromBackup(_ url: URL) throws {
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        var target = url
        try target.setResourceValues(values)
    }
}

/// Keeps the cache of the signed-in account in memory and writes it at most
/// once a second, off the main actor. Only a change of a name, a new session
/// or a dropped one causes a write; the time of a row moves with it. A write
/// that fails is logged and changes nothing else.
actor NotificationNameCacheWriter {
    private static let logger = Logger(subsystem: "com.mobaide.app", category: "NotificationNameCache")

    private let files: NotificationNameCacheFiles
    private let signedInUserId: @Sendable () -> String?
    private let now: @Sendable () -> Date
    private let writeDelay: Duration

    private var userId: String?
    private var cache = NotificationNameCache()
    private var writeTask: Task<Void, Never>?

    init(
        files: NotificationNameCacheFiles,
        signedInUserId: @escaping @Sendable () -> String?,
        now: @escaping @Sendable () -> Date = { Date() },
        writeDelay: Duration = .seconds(1)
    ) {
        self.files = files
        self.signedInUserId = signedInUserId
        self.now = now
        self.writeDelay = writeDelay
    }

    /// The signed-in account: its file is read, and the files of every other
    /// account are deleted.
    func activate(userId: String) {
        guard userId != self.userId else { return }
        cancelWrite()
        self.userId = userId
        files.deleteAll(except: userId)
        cache = files.read(userId: userId) ?? NotificationNameCache()
    }

    /// No account is signed in. The file stays: an expired session keeps it.
    func deactivate() {
        cancelWrite()
        userId = nil
        cache = NotificationNameCache()
    }

    /// The whole agent list of the account replaces the stored one.
    func replaceAgents(_ agents: [String: String]) {
        guard userId != nil, agents != cache.agents else { return }
        cache.agents = agents
        scheduleWrite()
    }

    func record(_ sessions: [String: NotificationNameCache.Session]) {
        guard userId != nil, !sessions.isEmpty else { return }
        let time = now().timeIntervalSince1970
        var changed = false
        for (sessionId, session) in sessions {
            var entry = session
            entry.updated_at = time
            if let stored = cache.sessions[sessionId], stored.sameNames(as: entry) {
                cache.sessions[sessionId]?.updated_at = time
            } else {
                cache.sessions[sessionId] = entry
                changed = true
            }
        }
        let excess = cache.sessions.count - NotificationNameCache.maxSessions
        if excess > 0 {
            let oldest = cache.sessions.sorted { $0.value.updated_at < $1.value.updated_at }.prefix(excess)
            for (sessionId, _) in oldest { cache.sessions[sessionId] = nil }
            changed = true
        }
        if changed { scheduleWrite() }
    }

    private func scheduleWrite() {
        guard writeTask == nil else { return }
        writeTask = Task { [weak self, writeDelay] in
            try? await Task.sleep(for: writeDelay)
            guard !Task.isCancelled else { return }
            await self?.flush()
        }
    }

    private func cancelWrite() {
        writeTask?.cancel()
        writeTask = nil
    }

    private func flush() {
        writeTask = nil
        guard let userId else { return }
        let signedInUserId = signedInUserId
        do {
            try files.write(cache, userId: userId, onlyIf: { signedInUserId() == userId })
        } catch {
            Self.logger.info("Could not write the notification name cache")
        }
    }
}
