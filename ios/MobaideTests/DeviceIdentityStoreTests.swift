import XCTest
@testable import Mobaide

final class DeviceIdentityStoreTests: XCTestCase {
    func testGetOrCreateDeviceIdIsStable() {
        let keychain = InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly)
        let store = DeviceIdentityStore(keychain: keychain)

        let first = store.getOrCreateDeviceId()
        let second = store.getOrCreateDeviceId()

        XCTAssertFalse(first.isEmpty)
        XCTAssertEqual(first, second)
        XCTAssertNotNil(UUID(uuidString: first))
    }

    /// The name goes to the relay, the device hello and "Approved by": a model
    /// that the table does not know yet gets its generic name, never the raw
    /// identifier.
    func testADeviceNameIsAProductNameAndNeverTheModelIdentifier() {
        XCTAssertEqual(DeviceModelNames.productName(for: "iPhone17,2"), "iPhone 16 Pro Max")
        let unknown = [
            ("iPhone99,1", "iPhone"), ("iPad99,1", "iPad"), ("iPod99,1", "iPod touch"),
            ("arm64", "Apple device"), ("", "Apple device"),
        ]
        for (identifier, generic) in unknown {
            XCTAssertEqual(DeviceModelNames.productName(for: identifier), generic, identifier)
        }
    }

    func testWiredAccessibilityIsThisDeviceOnly() {
        let keychain = InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly)
        let store = DeviceIdentityStore(keychain: keychain)
        XCTAssertEqual(store.keychain.accessibility, .afterFirstUnlockThisDeviceOnly)
    }

    func testConcurrentFirstCallsAgreeOnOnePersistedId() async {
        let keychain = InMemoryKeychainStore(accessibility: .afterFirstUnlockThisDeviceOnly)
        let store = DeviceIdentityStore(keychain: keychain)

        let ids = await withTaskGroup(of: String.self, returning: Set<String>.self) { group in
            for _ in 0..<20 {
                group.addTask { store.getOrCreateDeviceId() }
            }
            var collected = Set<String>()
            for await id in group {
                collected.insert(id)
            }
            return collected
        }

        XCTAssertEqual(ids.count, 1, "check-then-create must be race-free")
        XCTAssertEqual(keychain.string(forKey: DeviceIdentityStore.keyDeviceUuid), ids.first)
    }
}
