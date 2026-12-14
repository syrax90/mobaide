import Foundation
import os

/// Mirror of Android `DeviceIdentityStore`: a stable per-install device
/// UUID used for device management and pairing. Stored in the keychain
/// with **ThisDeviceOnly** accessibility so it is never backed up or
/// migrated to another device — a restore must not clone the device id
/// (Android achieves the same via backup-exclusion rules).
struct DeviceIdentityStore: Sendable {
    static let service = "device_identity"
    static let keyDeviceUuid = "device_uuid"

    let keychain: any KeychainStoring

    // Serializes the check-then-create sequence so concurrent first-run
    // callers all get the one persisted UUID (Android parity: DataStore
    // `edit` transaction).
    private let creationLock = OSAllocatedUnfairLock()

    init(keychain: any KeychainStoring) {
        self.keychain = keychain
    }

    func getOrCreateDeviceId() -> String {
        creationLock.withLock {
            if let existing = keychain.string(forKey: Self.keyDeviceUuid) {
                return existing
            }
            let fresh = UUID().uuidString
            keychain.set(fresh, forKey: Self.keyDeviceUuid)
            return fresh
        }
    }

    /// The product name of this device, e.g. "iPhone 16 Pro Max": the one
    /// name that the relay, the device hello, the approval code and
    /// "Approved by" carry. `UIDevice.current.name` gives only the generic
    /// model since iOS 16.
    func getDeviceName() -> String {
        DeviceModelNames.productName(for: Self.hardwareModelIdentifier())
    }

    /// On the simulator, the identifier of the simulated model.
    static func hardwareModelIdentifier() -> String {
        #if targetEnvironment(simulator)
        if let simulated = ProcessInfo.processInfo.environment["SIMULATOR_MODEL_IDENTIFIER"], !simulated.isEmpty {
            return simulated
        }
        #endif
        var systemInfo = utsname()
        uname(&systemInfo)
        return withUnsafeBytes(of: &systemInfo.machine) { rawBuffer in
            guard let base = rawBuffer.baseAddress else { return "" }
            return String(cString: base.assumingMemoryBound(to: CChar.self))
        }
    }
}
