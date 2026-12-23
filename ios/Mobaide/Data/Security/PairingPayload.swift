import Foundation

/// Parsed `MOBA1|relay|nonce|fp|exp` QR pairing payload (Android
/// `ParsedQrPairingPayload`). `expUnix` is absolute Unix **seconds**; the
/// expiry comparison lives in the pairing state machine, not the parser.
struct ParsedQrPairingPayload: Equatable, Sendable {
    let version: String
    let relayUrl: String
    let nonce: String
    let trustKeyFp: String
    let expUnix: Int64
}

/// Parsed `MOBA2|relay|nonce|fp|exp|agent_key|pairing_secret|agent_id`
/// (PROTOCOL.md, "Secure channel pairing code version 2"). Exactly one of
/// `nonce` and `agentId` is set. The value holds a secret: its description
/// shows none of it, and no code writes it to a log or to storage.
struct ParsedPairingCodeV2: Equatable, Sendable, CustomStringConvertible, CustomDebugStringConvertible {
    let relayUrl: String
    let nonce: String
    let trustKeyFp: String
    let expUnix: Int64
    /// The agent public key, 64 lowercase hex characters.
    let agentKey: String
    /// The one-time pairing secret, 64 lowercase hex characters.
    let pairingSecret: String
    let agentId: String

    /// An enrolment code of a computer that is already paired: no relay claim.
    var isEnrolmentCode: Bool { PairingPayload.isBlank(nonce) }

    var agentKeyBytes: Data {
        var bytes = Data(capacity: agentKey.utf8.count / 2)
        var index = agentKey.startIndex
        while let next = agentKey.index(index, offsetBy: 2, limitedBy: agentKey.endIndex),
              let byte = UInt8(agentKey[index..<next], radix: 16) {
            bytes.append(byte)
            index = next
        }
        return bytes
    }

    var description: String { "ParsedPairingCodeV2" }
    var debugDescription: String { description }
}

enum PairingCode: Equatable, Sendable {
    case version1(ParsedQrPairingPayload)
    case version2(ParsedPairingCodeV2)
}

/// Port of Android `QrPairingScanner.parseMoba1`, plus the version 2 code and
/// the link form.
enum PairingPayload {
    private static let keyHexLength = 64

    /// A pairing code from a scan or a paste: `MOBA1` or `MOBA2` text, or
    /// the link `{web origin}/pair#{base64url(code)}`.
    static func parse(_ raw: String) -> PairingCode? {
        let text = codeText(fromLink: raw) ?? raw
        if let payload = parseMoba1(text) { return .version1(payload) }
        if let payload = parseMoba2(text) { return .version2(payload) }
        return nil
    }

    /// Parse `MOBA1|relay|nonce|fp|exp`. Returns nil on any malformedness
    /// (wrong field count, unknown version, blank relay/nonce/fingerprint, or a
    /// non-integer expiry). Expiry is not range-checked here.
    static func parseMoba1(_ raw: String) -> ParsedQrPairingPayload? {
        let parts = raw.split(separator: "|", omittingEmptySubsequences: false).map(String.init)
        guard parts.count == 5 else { return nil }
        let (version, relayUrl, nonce, trustKeyFp, expStr) = (parts[0], parts[1], parts[2], parts[3], parts[4])
        guard version == "MOBA1" else { return nil }
        guard !isBlank(relayUrl), !isBlank(nonce), !isBlank(trustKeyFp) else { return nil }
        guard let expUnix = Int64(expStr) else { return nil }
        return ParsedQrPairingPayload(
            version: version,
            relayUrl: relayUrl,
            nonce: nonce,
            trustKeyFp: trustKeyFp,
            expUnix: expUnix
        )
    }

    /// Parse the eight fields of a `MOBA2` text. The rules are pinned by
    /// `tests/protocol_fixtures/pairing/qr_payload_v2.json`: values are stored
    /// as they are, blankness is tested after trimming, and the expiry is not
    /// compared with the clock here.
    static func parseMoba2(_ raw: String) -> ParsedPairingCodeV2? {
        let parts = raw.split(separator: "|", omittingEmptySubsequences: false).map(String.init)
        guard parts.count == 8, parts[0] == "MOBA2" else { return nil }
        let (relayUrl, nonce, trustKeyFp, agentId) = (parts[1], parts[2], parts[3], parts[7])
        guard !isBlank(relayUrl), !isBlank(trustKeyFp) else { return nil }
        guard isBlank(nonce) != isBlank(agentId) else { return nil }
        guard isBlank(agentId) || WireID.isValidAgentId(agentId) else { return nil }
        guard let expUnix = Int64(parts[4]) else { return nil }
        guard isKeyHex(parts[5]), isKeyHex(parts[6]) else { return nil }
        return ParsedPairingCodeV2(
            relayUrl: relayUrl,
            nonce: nonce,
            trustKeyFp: trustKeyFp,
            expUnix: expUnix,
            agentKey: parts[5],
            pairingSecret: parts[6],
            agentId: agentId
        )
    }

    /// The code inside a pairing link, or nil when `raw` is not such a link.
    /// The code is the fragment: base64url of the UTF-8 text, without padding.
    static func codeText(fromLink raw: String) -> String? {
        let link = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let hash = link.firstIndex(of: "#") else { return nil }
        let head = link[..<hash]
        guard head.hasPrefix("https://") || head.hasPrefix("http://"), head.hasSuffix("/pair") else { return nil }
        var encoded = link[link.index(after: hash)...]
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/")
        while encoded.hasSuffix("=") {
            encoded.removeLast()
        }
        guard !encoded.isEmpty else { return nil }
        encoded += String(repeating: "=", count: (4 - encoded.count % 4) % 4)
        guard let data = Data(base64Encoded: encoded) else { return nil }
        return String(data: data, encoding: .utf8)
    }

    /// When a pairing code ends, in the words of the web client. The code is
    /// still valid here.
    static func expiresIn(_ expUnix: Int64, now: Date) -> String {
        let minutes = max(0, expUnix - Int64(now.timeIntervalSince1970)) / 60
        switch minutes {
        case 0: return "in under a minute"
        case 1: return "in 1 minute"
        default: return "in \(minutes) minutes"
        }
    }

    static func isBlank(_ value: String) -> Bool {
        value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private static func isKeyHex(_ value: String) -> Bool {
        value.utf8.count == keyHexLength && value.utf8.allSatisfy { byte in
            (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(byte)
                || (UInt8(ascii: "a")...UInt8(ascii: "f")).contains(byte)
        }
    }
}
