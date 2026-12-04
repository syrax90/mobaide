import Foundation
import Security

/// Data-protection class for keychain items, mirroring the storage split
/// mandated by the port: agent/user credentials survive reboot-locked
/// background work (`afterFirstUnlock`), while the device identity must
/// never be backed up or transferred to another device
/// (`afterFirstUnlockThisDeviceOnly`).
enum KeychainAccessibility: Sendable {
    case afterFirstUnlock
    case afterFirstUnlockThisDeviceOnly

    var secAttrAccessible: CFString {
        switch self {
        case .afterFirstUnlock:
            return kSecAttrAccessibleAfterFirstUnlock
        case .afterFirstUnlockThisDeviceOnly:
            return kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        }
    }
}

/// What a read found. `unavailable` means that the keychain cannot answer now
/// (for example before the first unlock after a restart): the item can exist.
enum KeychainReadResult: Sendable, Equatable {
    case found(Data)
    case notFound
    case unavailable
}

/// Thin key-value facade over the keychain (one instance per Android
/// EncryptedSharedPreferences file). Implementations must be thread-safe.
protocol KeychainStoring: Sendable {
    var accessibility: KeychainAccessibility { get }

    func data(forKey key: String) -> Data?
    func set(_ data: Data, forKey key: String)
    func removeValue(forKey key: String)
    func removeAll()

    /// A read that tells "no item" apart from "cannot read".
    func read(forKey key: String) -> KeychainReadResult

    /// Adds an item and never touches an item that exists. False when the item
    /// exists or the keychain did not take it.
    func add(_ data: Data, forKey key: String) -> Bool

    /// Changes the value of an item in place, or adds the item when there is
    /// none. It never deletes first, so a failure keeps the old value.
    func update(_ data: Data, forKey key: String) -> Bool
}

extension KeychainStoring {
    func string(forKey key: String) -> String? {
        data(forKey: key).map { String(decoding: $0, as: UTF8.self) }
    }

    func set(_ string: String, forKey key: String) {
        set(Data(string.utf8), forKey: key)
    }
}
