import XCTest
@testable import Mobaide

/// The question before strict mode turns on names the account's devices that
/// the computer will refuse (PROTOCOL.md "Secure channel strict mode"):
/// the account's devices whose ID is not on the computer's list.
@MainActor
final class SecureDevicesModelTests: XCTestCase {
    private func enrolled(_ deviceId: String) -> SecureDeviceRecord {
        SecureDeviceRecord(
            device_key: String(repeating: "a", count: 64), name: "iPhone", platform: "ios", device_id: deviceId,
            added_at: "2026-12-01T10:00:00Z", added_by: SecureDeviceRecord.addedByPairing, approved_by: nil,
            last_seen_at: nil
        )
    }

    private func account(_ deviceId: String, _ name: String?) -> DeviceResponse {
        DeviceResponse(device_id: deviceId, name: name, created_at: "2026-12-01T10:00:00Z", last_seen_at: nil)
    }

    func testTheDevicesThatLoseAccessAreTheAccountDevicesThatAreNotOnTheList() {
        let outsiders = SecureDevicesModel.devicesOutside(
            [
                account("0F8FAD5B-D9CB-469F-A165-70867728950E", "iPhone"),
                account("9b2d7c41-0000-4000-8000-000000000001", "Pixel"),
                account("5c6e1f20-0000-4000-8000-000000000002", "  "),
                account("7d1a0c33-0000-4000-8000-000000000003", nil),
                account("", "Old phone"),
            ],
            enrolled: [enrolled("0f8fad5b-d9cb-469f-a165-70867728950e"), enrolled("")]
        )

        XCTAssertEqual(
            outsiders, ["Pixel", "Unnamed device", "Unnamed device", "Old phone"],
            "a blank ID on the list matches no device"
        )
    }
}
