import Foundation

/// One record of an agent's device list (PROTOCOL.md, "Secure channel device list").
struct SecureDeviceRecord: Codable, Equatable, Sendable {
    static let addedByPairing = "pairing"
    static let addedByApproval = "approval"

    let device_key: String
    let name: String
    let platform: String
    let device_id: String
    let added_at: String
    let added_by: String
    let approved_by: String?
    let last_seen_at: String?
}

/// `GET /api/secure/devices`, on the request channel only.
struct SecureDeviceListResponse: Codable, Equatable, Sendable {
    let devices: [SecureDeviceRecord]
    let refuse_browsers: Bool
    /// The device key of the caller.
    let this_device: String
    /// The mode (PROTOCOL.md, "Secure channel strict mode"). nil: an agent
    /// from before strict mode, which takes no `strict_mode` setting.
    var strict_mode: Bool?
}

/// The payload of `secure_devices.changed`: the list without `this_device`.
struct SecureDevicesChangedPayload: Codable, Equatable, Sendable {
    let devices: [SecureDeviceRecord]
    let refuse_browsers: Bool
    var strict_mode: Bool?
}

/// The add order, `POST /api/secure/devices`.
struct SecureDeviceAddOrder: Codable, Equatable, Sendable {
    let device_key: String
    let name: String
    let platform: String
    let device_id: String
    /// Unix seconds on this device when the user approved. A queued entry
    /// keeps its first body, so this value too.
    let ordered_at: Int64
}

/// The remove order, `POST /api/secure/devices/remove`: exactly one of
/// `device_key` and `device_id`, and `ordered_at`.
struct SecureDeviceRemoveOrder: Codable, Equatable, Sendable {
    var device_key: String?
    var device_id: String?
    /// Unix seconds on this device when the user gave the order.
    var ordered_at: Int64

    func encode(to encoder: any Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encodeIfPresent(device_key, forKey: .device_key)
        try container.encodeIfPresent(device_id, forKey: .device_id)
        try container.encode(ordered_at, forKey: .ordered_at)
    }
}

/// `PUT /api/secure/settings` and its answer. An order holds one or both
/// keys; an absent key does not go on the wire. An agent from before strict
/// mode answers without `strict_mode`.
struct SecureSettingsBody: Codable, Equatable, Sendable {
    var refuse_browsers: Bool?
    var strict_mode: Bool?
}

/// `POST /api/device-links` on the relay.
struct DeviceLinkCreateResponse: Codable, Equatable, Sendable {
    let link_id: String
    /// Unix seconds.
    let expires_at: Int64
}

/// `GET /api/device-links/{link_id}`: `waiting`, or `ready` with the sealed value.
struct DeviceLinkStatusResponse: Codable, Equatable, Sendable, CustomStringConvertible {
    static let ready = "ready"

    let status: String
    let sealed: String?

    var description: String { "DeviceLinkStatusResponse(\(status))" }
}

/// `PUT /api/device-links/{link_id}`. The value is never logged.
struct DeviceLinkSealRequest: Codable, Equatable, Sendable, CustomStringConvertible {
    let sealed: String

    var description: String { "DeviceLinkSealRequest" }
}
