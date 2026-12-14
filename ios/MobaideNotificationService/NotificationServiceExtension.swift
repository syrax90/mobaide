import Foundation
import UserNotifications

/// Fills in the text of an attention push from the names that the app keeps
/// in the App Group container (`NotificationNameCache`). Nothing leaves the
/// phone: with no entry, or on any error, the push keeps the text of the relay.
/// Only the title, the subtitle and the body change.
final class NotificationServiceExtension: UNNotificationServiceExtension, @unchecked Sendable {
    private struct Pending {
        let original: UNNotificationContent
        let deliver: (UNNotificationContent) -> Void
    }

    private let lock = NSLock()
    private var pending: Pending?

    override func didReceive(
        _ request: UNNotificationRequest,
        withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void
    ) {
        lock.withLock { pending = Pending(original: request.content, deliver: contentHandler) }
        finish(with: filled(request.content) ?? request.content)
    }

    override func serviceExtensionTimeWillExpire() {
        guard let original = lock.withLock({ pending?.original }) else { return }
        finish(with: original)
    }

    private func finish(with content: UNNotificationContent) {
        let deliver = lock.withLock { () -> ((UNNotificationContent) -> Void)? in
            defer { pending = nil }
            return pending?.deliver
        }
        deliver?(content)
    }

    private func filled(_ original: UNNotificationContent) -> UNNotificationContent? {
        guard
            let folder = NotificationNameCacheLocation.folder(),
            let alert = NotificationNameCache.alert(for: original.userInfo, folder: folder),
            let content = original.mutableCopy() as? UNMutableNotificationContent
        else { return nil }
        content.title = alert.title
        content.body = alert.body
        if let subtitle = alert.subtitle { content.subtitle = subtitle }
        return content
    }
}
