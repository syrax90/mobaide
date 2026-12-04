import Foundation

struct InvalidWireID: Error, Equatable {}

/// The IDs that the relay, an agent, a pairing code, a push payload or a deep
/// link give to this app. They are values: checked where they enter, put into
/// a route as one encoded part, and never read back out of a route to decide
/// anything. An ID that fails its check is refused: no pin, no connection,
/// no call.
enum WireID {
    static let maxSessionIdBytes = 255
    private static let maxNameLength = 64

    /// `[A-Za-z0-9_-]{1,64}`
    static func isValidAgentId(_ id: String) -> Bool {
        isName(id)
    }

    /// The relay chooses the user ID in its sign-in answer. The key store
    /// uses it in item names, so it has the same form as an agent ID.
    static func isValidUserId(_ id: String) -> Bool {
        isName(id)
    }

    /// A session ID becomes one part of a path. It must not be able to change
    /// the shape of that path, also after percent-decoding.
    static func isValidSessionId(_ id: String) -> Bool {
        guard !id.isEmpty, id != ".", id != "..", id.utf8.count <= maxSessionIdBytes else { return false }
        return !id.unicodeScalars.contains { scalar in
            scalar == "/" || scalar == "?" || scalar == "#" || scalar.properties.generalCategory == .control
        }
    }

    /// The session ID as one percent-encoded path part.
    static func sessionPathSegment(_ id: String) throws -> String {
        guard isValidSessionId(id) else { throw InvalidWireID() }
        return AgentAPI.encodePathSegment(id)
    }

    private static func isName(_ id: String) -> Bool {
        (1...maxNameLength).contains(id.utf8.count) && id.utf8.allSatisfy { byte in
            switch byte {
            case UInt8(ascii: "A")...UInt8(ascii: "Z"), UInt8(ascii: "a")...UInt8(ascii: "z"),
                 UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: "_"), UInt8(ascii: "-"):
                true
            default:
                false
            }
        }
    }
}
