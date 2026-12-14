import CryptoKit
import Foundation

/// Device approval (PROTOCOL.md, "Secure channel device approval"): the
/// approval code that a new device shows, and the agent keys and approval
/// tickets that an enrolled device seals for it with the link secret of that
/// code.
///
/// The relay carries the sealed value. Without the link secret it can neither
/// read it nor make one that the new device accepts, so an agent key comes
/// from the relay only inside a value that opened with that secret.
enum DeviceLink {
    /// The code of a client from before approval tickets: eight fields, no caps.
    static let codeTag = "MOBAD"
    /// The code with a ninth field: what the new device can read.
    static let capsCodeTag = "MOBAE"
    /// The cap of a device that reads approval tickets.
    static let ticketCap = "ticket"
    static let maxCaps = 8
    static let maxCapLength = 16
    static let secretLength = 32
    static let nonceLength = 12
    static let tagLength = 16
    static let maxSealedCharacters = 131_072
    static let maxPlaintextLength = 65_536
    static let maxAgents = 64
    static let maxTicketCharacters = 1_024
    /// A code whose expiry passed more than this many seconds ago is refused.
    static let expiryGrace: Int64 = 60
    static let platforms: Set<String> = ["android", DeviceHello.platformIOS, "web"]
    private static let label = Data("MobaideDeviceLink".utf8)
    private static let version: UInt8 = 1

    // MARK: - Field rules

    /// 32 lowercase hex characters.
    static func isLinkId(_ value: String) -> Bool {
        value.utf8.count == 32 && value.utf8.allSatisfy(isLowerHex)
    }

    /// 64 lowercase hex characters: a key or a link secret.
    static func isKeyHex(_ value: String) -> Bool {
        value.utf8.count == 64 && value.utf8.allSatisfy(isLowerHex)
    }

    /// The relay device ID: `xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx` with hex digits.
    static func isDeviceId(_ value: String) -> Bool {
        let bytes = Array(value.utf8)
        guard bytes.count == 36 else { return false }
        for (index, byte) in bytes.enumerated() {
            if [8, 13, 18, 23].contains(index) {
                guard byte == UInt8(ascii: "-") else { return false }
            } else {
                guard isLowerHex(byte) || (UInt8(ascii: "A")...UInt8(ascii: "F")).contains(byte) else { return false }
            }
        }
        return true
    }

    /// 1 to 8 names, each 1 to 16 characters from `[a-z0-9_]`, each one time.
    static func isValidCaps(_ caps: [String]) -> Bool {
        (1...maxCaps).contains(caps.count) && Set(caps).count == caps.count && caps.allSatisfy { cap in
            (1...maxCapLength).contains(cap.utf8.count) && cap.utf8.allSatisfy { byte in
                (UInt8(ascii: "a")...UInt8(ascii: "z")).contains(byte)
                    || (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(byte) || byte == UInt8(ascii: "_")
            }
        }
    }

    /// The form of an approval ticket: 1 to 1,024 characters of canonical
    /// base64url. Only the agent can tell whether a ticket opens.
    static func isTicketText(_ value: String) -> Bool {
        (1...maxTicketCharacters).contains(value.utf8.count) && base64URLDecode(value) != nil
    }

    /// True for a text that starts as an approval code, with or without caps.
    static func hasCodeTag(_ text: String) -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.hasPrefix(capsCodeTag + "|") || trimmed.hasPrefix(codeTag + "|")
    }

    private static func isLowerHex(_ byte: UInt8) -> Bool {
        (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(byte) || (UInt8(ascii: "a")...UInt8(ascii: "f")).contains(byte)
    }

    static func hex(_ data: Data) -> String {
        data.map { String(format: "%02x", $0) }.joined()
    }

    /// The bytes of a lowercase hex text, or nil when it is not one.
    static func bytes(hex: String) -> Data? {
        let digits = Array(hex.utf8)
        guard digits.count.isMultiple(of: 2), digits.allSatisfy(isLowerHex) else { return nil }
        var data = Data(capacity: digits.count / 2)
        var index = 0
        while index < digits.count {
            guard let byte = UInt8(String(decoding: digits[index...index + 1], as: UTF8.self), radix: 16) else {
                return nil
            }
            data.append(byte)
            index += 2
        }
        return data
    }

    // MARK: - base64url

    static func base64URLEncode(_ data: Data) -> String {
        var text = data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
        while text.hasSuffix("=") {
            text.removeLast()
        }
        return text
    }

    /// Strict base64url with no padding: a text that is not the only
    /// encoding of its bytes is refused, so every implementation agrees.
    static func base64URLDecode(_ text: String) -> Data? {
        let isAlphabet = text.utf8.allSatisfy { byte in
            switch byte {
            case UInt8(ascii: "A")...UInt8(ascii: "Z"), UInt8(ascii: "a")...UInt8(ascii: "z"),
                 UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: "-"), UInt8(ascii: "_"):
                true
            default:
                false
            }
        }
        guard !text.isEmpty, isAlphabet, text.utf8.count % 4 != 1 else { return nil }
        var standard = text
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        standard += String(repeating: "=", count: (4 - standard.utf8.count % 4) % 4)
        guard let data = Data(base64Encoded: standard), base64URLEncode(data) == text else { return nil }
        return data
    }

    /// The text of UTF-8 bytes, or nil when they are not valid UTF-8.
    static func utf8Text(_ data: Data) -> String? {
        let text = String(decoding: data, as: UTF8.self)
        return Data(text.utf8) == data ? text : nil
    }

    // MARK: - Sealed agent keys

    /// `MobaideDeviceLink`, the version byte, the ASCII link ID, the 32 key bytes.
    static func associatedData(linkId: String, deviceKey: Data) throws -> Data {
        guard isLinkId(linkId), deviceKey.count == 32 else {
            throw SecureChannelArgumentError("the link ID or the device key has a wrong form")
        }
        return label + Data([version]) + Data(linkId.utf8) + deviceKey
    }

    /// Seals any bytes: the nonce, then the ciphertext and its tag, as base64url.
    static func seal(
        _ plaintext: Data,
        secret: Data,
        linkId: String,
        deviceKey: Data,
        nonce: Data? = nil
    ) throws -> String {
        guard secret.count == secretLength else { throw SecureChannelArgumentError("the link secret has 32 bytes") }
        let nonce = try nonce.map(AES.GCM.Nonce.init(data:)) ?? AES.GCM.Nonce()
        let box = try AES.GCM.seal(
            plaintext,
            using: SymmetricKey(data: secret),
            nonce: nonce,
            authenticating: try associatedData(linkId: linkId, deviceKey: deviceKey)
        )
        return base64URLEncode(Data(nonce) + box.ciphertext + box.tag)
    }

    /// The new device's side. Throws for a value that does not open or that
    /// breaks any rule: the caller then pins nothing.
    static func open(_ sealed: String, secret: Data, linkId: String, deviceKey: Data) throws -> LinkedAgents {
        guard (1...maxSealedCharacters).contains(sealed.utf8.count) else {
            throw DeviceLinkError("the sealed value has a wrong length")
        }
        guard let raw = base64URLDecode(sealed), raw.count >= nonceLength + tagLength else {
            throw DeviceLinkError("the sealed value is not base64url")
        }
        let plaintext: Data
        do {
            guard secret.count == secretLength else { throw DeviceLinkError("the link secret has 32 bytes") }
            let box = try AES.GCM.SealedBox(
                nonce: AES.GCM.Nonce(data: raw.prefix(nonceLength)),
                ciphertext: raw.dropFirst(nonceLength).dropLast(tagLength),
                tag: raw.suffix(tagLength)
            )
            plaintext = try AES.GCM.open(
                box,
                using: SymmetricKey(data: secret),
                authenticating: try associatedData(linkId: linkId, deviceKey: deviceKey)
            )
        } catch {
            throw DeviceLinkError("the sealed value does not open")
        }
        guard plaintext.count <= maxPlaintextLength else { throw DeviceLinkError("the plaintext is too long") }
        guard let value = try? JSONSerialization.jsonObject(with: plaintext, options: [.fragmentsAllowed]) else {
            throw DeviceLinkError("the plaintext is not JSON")
        }
        let linked = try LinkedAgents(json: value)
        try linked.check()
        return linked
    }
}

struct DeviceLinkError: Error, Equatable, CustomStringConvertible {
    let description: String

    init(_ description: String) {
        self.description = description
    }
}

/// `MOBAE|{link_id}|{exp_unix}|{device_key}|{link_secret}|{device_id}|{platform}|{name}|{caps}`,
/// or the `MOBAD` text of an older client: the same first eight fields and no caps.
///
/// The value holds the link secret: its description shows none of it, and no
/// code writes it to a log, to storage or to a server.
struct ApprovalCode: Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    let linkId: String
    let expUnix: Int64
    /// The public key of the new device, 64 lowercase hex characters.
    let deviceKey: String
    let linkSecret: String
    let deviceId: String
    let platform: String
    let name: String
    /// What the new device can read. Empty for a `MOBAD` code.
    var caps: [String] = []

    /// The new device reads approval tickets.
    var readsTickets: Bool { caps.contains(DeviceLink.ticketCap) }

    /// The text of the code: `MOBAE` with caps, else `MOBAD`. Throws when a
    /// field breaks its rule.
    func encoded() throws -> String {
        guard DeviceLink.isLinkId(linkId), DeviceLink.isKeyHex(deviceKey), DeviceLink.isKeyHex(linkSecret),
              DeviceLink.isDeviceId(deviceId), DeviceLink.platforms.contains(platform),
              DeviceHello.isValidName(name), caps.isEmpty || DeviceLink.isValidCaps(caps)
        else { throw SecureChannelArgumentError("an approval code field breaks its rule") }
        let encodedName = DeviceLink.base64URLEncode(Data(name.utf8))
        let fields = [linkId, String(expUnix), deviceKey, linkSecret, deviceId, platform, encodedName]
        return (caps.isEmpty
            ? [DeviceLink.codeTag] + fields
            : [DeviceLink.capsCodeTag] + fields + [caps.joined(separator: ",")]
        ).joined(separator: "|")
    }

    /// nil for any text that breaks a rule.
    static func parse(_ text: String) -> ApprovalCode? {
        var parts = text.split(separator: "|", omittingEmptySubsequences: false).map(String.init)
        let caps: [String]
        if parts.count == 9, parts[0] == DeviceLink.capsCodeTag {
            caps = parts.removeLast().split(separator: ",", omittingEmptySubsequences: false).map(String.init)
            guard DeviceLink.isValidCaps(caps) else { return nil }
        } else if parts.count == 8, parts[0] == DeviceLink.codeTag {
            caps = []
        } else {
            return nil
        }
        let (linkId, expText, deviceKey, secret, deviceId, platform, encodedName) =
            (parts[1], parts[2], parts[3], parts[4], parts[5], parts[6], parts[7])
        guard DeviceLink.isLinkId(linkId), let expUnix = parseExpiry(expText) else { return nil }
        guard DeviceLink.isKeyHex(deviceKey), DeviceLink.isKeyHex(secret) else { return nil }
        guard DeviceLink.isDeviceId(deviceId), DeviceLink.platforms.contains(platform) else { return nil }
        guard let rawName = DeviceLink.base64URLDecode(encodedName),
              let name = DeviceLink.utf8Text(rawName),
              DeviceHello.isValidName(name)
        else { return nil }
        return ApprovalCode(
            linkId: linkId,
            expUnix: expUnix,
            deviceKey: deviceKey,
            linkSecret: secret,
            deviceId: deviceId.lowercased(),
            platform: platform,
            name: name,
            caps: caps
        )
    }

    /// A signed 64-bit decimal integer in its one canonical form: ASCII
    /// digits with an optional `-`, no `+`, no leading zero, no `-0`.
    /// `Int64(_:)` alone also takes "+5" and "007", so the form is checked first.
    private static func parseExpiry(_ text: String) -> Int64? {
        let bytes = Array(text.utf8)
        let digits = bytes.first == UInt8(ascii: "-") ? bytes.dropFirst() : bytes[...]
        guard let first = digits.first,
              digits.allSatisfy({ (UInt8(ascii: "0")...UInt8(ascii: "9")).contains($0) })
        else { return nil }
        if first == UInt8(ascii: "0") {
            guard bytes == [UInt8(ascii: "0")] else { return nil }
        }
        return Int64(text)
    }

    var deviceKeyBytes: Data? { DeviceLink.bytes(hex: deviceKey) }
    var linkSecretBytes: Data? { DeviceLink.bytes(hex: linkSecret) }

    /// True when the expiry passed more than `DeviceLink.expiryGrace` seconds ago.
    func isExpired(now: Date) -> Bool {
        expUnix < Int64(now.timeIntervalSince1970) - DeviceLink.expiryGrace
    }

    var description: String { "ApprovalCode" }
    var debugDescription: String { description }
}

/// The plaintext of a sealed value: who approved, and the agents with their
/// keys and their approval tickets.
struct LinkedAgents: Equatable, Sendable {
    enum Order: String, Sendable {
        /// The new device carries an approval ticket to the agent.
        case ticket
        case sent
        case queued
    }

    struct Agent: Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
        let agentId: String
        /// 64 lowercase hex characters.
        let agentKey: String
        let order: Order
        /// The approval ticket, with the order `ticket` only.
        var ticket: String?

        // A ticket is never written to a log.
        var description: String { "LinkedAgents.Agent(\(agentId), \(order.rawValue))" }
        var debugDescription: String { description }
    }

    let approvedByName: String
    let approvedByPlatform: String
    let agents: [Agent]

    init(approvedByName: String, approvedByPlatform: String, agents: [Agent]) {
        self.approvedByName = approvedByName
        self.approvedByPlatform = approvedByPlatform
        self.agents = agents
    }

    /// The shape only; `check()` tests the rules. Keys that are not known are ignored.
    fileprivate init(json value: Any) throws {
        guard let object = value as? [String: Any],
              let approvedBy = object["approved_by"] as? [String: Any],
              let agents = object["agents"] as? [Any]
        else { throw DeviceLinkError("the plaintext has a wrong shape") }
        guard let name = approvedBy["name"] as? String, let platform = approvedBy["platform"] as? String else {
            throw DeviceLinkError("approved_by has a wrong shape")
        }
        var items: [Agent] = []
        for item in agents {
            guard let entry = item as? [String: Any],
                  let agentId = entry["agent_id"] as? String,
                  let agentKey = entry["agent_key"] as? String,
                  let orderText = entry["order"] as? String
            else { throw DeviceLinkError("an agent entry has a wrong shape") }
            guard let order = Order(rawValue: orderText) else { throw DeviceLinkError("an agent entry breaks a rule") }
            // With another order, a `ticket` key is a key that is not known.
            let ticket = order == .ticket ? entry["ticket"] as? String : nil
            guard order != .ticket || ticket != nil else { throw DeviceLinkError("an agent entry has no ticket") }
            items.append(Agent(agentId: agentId, agentKey: agentKey, order: order, ticket: ticket))
        }
        self.init(approvedByName: name, approvedByPlatform: platform, agents: items)
    }

    func check() throws {
        guard DeviceHello.isValidName(approvedByName) else { throw DeviceLinkError("the approved_by name breaks the name rule") }
        guard DeviceLink.platforms.contains(approvedByPlatform) else { throw DeviceLinkError("the approved_by platform is unknown") }
        guard agents.count <= DeviceLink.maxAgents else { throw DeviceLinkError("too many agents") }
        var seen = Set<String>()
        for agent in agents {
            guard WireID.isValidAgentId(agent.agentId), seen.insert(agent.agentId).inserted else {
                throw DeviceLinkError("an agent ID is not valid or occurs twice")
            }
            guard DeviceLink.isKeyHex(agent.agentKey) else { throw DeviceLinkError("an agent entry breaks a rule") }
            if agent.order == .ticket {
                guard let ticket = agent.ticket, DeviceLink.isTicketText(ticket) else {
                    throw DeviceLinkError("a ticket has a wrong form")
                }
            } else if agent.ticket != nil {
                throw DeviceLinkError("only the order ticket has a ticket")
            }
        }
    }

    /// The UTF-8 JSON object that the approving device seals.
    func encoded() throws -> Data {
        try check()
        let value: [String: Any] = [
            "approved_by": ["name": approvedByName, "platform": approvedByPlatform],
            "agents": agents.map { agent in
                var entry = ["agent_id": agent.agentId, "agent_key": agent.agentKey, "order": agent.order.rawValue]
                entry["ticket"] = agent.ticket
                return entry
            },
        ]
        let data = try JSONSerialization.data(withJSONObject: value, options: [.sortedKeys, .withoutEscapingSlashes])
        guard data.count <= DeviceLink.maxPlaintextLength else {
            throw SecureChannelArgumentError("the sealed plaintext is too long")
        }
        return data
    }
}
