import CryptoKit
import Foundation

/// Approval tickets (PROTOCOL.md, "Secure channel approval ticket"): the new device brings one
/// to the agent in the open request of its `requests` connection. The key comes from an X25519
/// agreement of the approver and agent long-term keys, and the associated data binds it to one
/// agent ID and the new device key, so only the agent can tell whether a ticket opens.
enum ApprovalTicket {
    static let nonceLength = 12
    /// The new device deletes a ticket this long after it stored it.
    static let maxAge: TimeInterval = 30 * 24 * 60 * 60
    private static let label = Data("MobaideApprovalTicket".utf8)
    private static let version: UInt8 = 1
    private static let maxAgentIdLength = 255

    /// The `reason` of the open result `approval_refused`. A reason that this
    /// client does not know reads as `ticketInvalid`.
    enum Refusal: String, Sendable, Equatable {
        case ticketInvalid = "ticket_invalid"
        case approverNotEnrolled = "approver_not_enrolled"
        case approverIsBrowser = "approver_is_browser"
        case orderOutOfDate = "order_out_of_date"
        case deviceRemovedLater = "device_removed_later"

        init(reason: String?) {
            self = reason.flatMap(Refusal.init(rawValue:)) ?? .ticketInvalid
        }
    }

    /// HKDF-SHA256 of the X25519 secret, with an empty salt and the label as
    /// info. The approving device and the agent get the same key. Throws for a
    /// secret of only zero bytes.
    static func key(privateKey: X25519KeyPair, publicKey: Data) throws -> SymmetricKey {
        let secret = try privateKey.agree(with: publicKey)
        return HKDF<SHA256>.deriveKey(
            inputKeyMaterial: SymmetricKey(data: secret), salt: Data(), info: label, outputByteCount: SHA256.byteCount
        )
    }

    /// `MobaideApprovalTicket`, the version byte, one byte with the length of
    /// the agent ID, the agent ID, the 32 bytes of each key.
    static func associatedData(agentId: String, approverKey: Data, deviceKey: Data) throws -> Data {
        let agent = Data(agentId.utf8)
        guard (1...maxAgentIdLength).contains(agent.count),
              approverKey.count == Noise.dhLength, deviceKey.count == Noise.dhLength
        else { throw SecureChannelArgumentError("the agent ID or a key has a wrong form") }
        return label + Data([version, UInt8(agent.count)]) + agent + approverKey + deviceKey
    }

    /// The JSON object of a ticket, with its keys in the order of the contract.
    /// No value needs an escape: the platform is one of three names, and the
    /// device ID holds only hex digits and `-`.
    static func plaintext(platform: String, deviceId: String, orderedAt: Int64) throws -> Data {
        guard DeviceLink.platforms.contains(platform), DeviceLink.isDeviceId(deviceId) else {
            throw SecureChannelArgumentError("the platform or the device ID has a wrong form")
        }
        return Data(
            #"{"v":\#(version),"platform":"\#(platform)","device_id":"\#(deviceId.lowercased())","ordered_at":\#(orderedAt)}"#
                .utf8
        )
    }

    /// The approving device's side: one ticket for one agent and one new
    /// device. base64url of the version byte, the approver key, the nonce, and
    /// the ciphertext with its tag. `nonce` is fixed only in the test vectors.
    static func make(
        approverKey: X25519KeyPair,
        agentKey: Data,
        agentId: String,
        deviceKey: Data,
        platform: String,
        deviceId: String,
        orderedAt: Int64,
        nonce: Data? = nil
    ) throws -> String {
        if let nonce, nonce.count != nonceLength {
            throw SecureChannelArgumentError("the nonce has 12 bytes")
        }
        let nonce = try nonce.map(AES.GCM.Nonce.init(data:)) ?? AES.GCM.Nonce()
        let box = try AES.GCM.seal(
            try plaintext(platform: platform, deviceId: deviceId, orderedAt: orderedAt),
            using: try key(privateKey: approverKey, publicKey: agentKey),
            nonce: nonce,
            authenticating: try associatedData(agentId: agentId, approverKey: approverKey.publicKey, deviceKey: deviceKey)
        )
        return DeviceLink.base64URLEncode(Data([version]) + approverKey.publicKey + Data(nonce) + box.ciphertext + box.tag)
    }
}

/// An approval ticket that this device holds for one agent until the agent
/// takes it. Its description shows none of it: a ticket is never written to a log.
struct HeldApprovalTicket: Codable, Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    let ticket: String
    /// The name of the approving device.
    let approved_by: String
    let stored_at: Date

    var description: String { "HeldApprovalTicket" }
    var debugDescription: String { description }
}
