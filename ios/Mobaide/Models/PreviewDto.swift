import Foundation

/// Dev-server previews (PROTOCOL.md "Dev-server preview"), pinned by
/// `tests/protocol_fixtures/dto/agent/Preview*.json`, `CreatePreviewRequest.json`
/// and `dto/central/PreviewLaunch*.json`.
struct PreviewGrant: Codable, Equatable, Sendable, Identifiable {
    let id: String
    let port: Int
    let session_id: String?
    let created_at: String
    let last_used_at: String?
    let expires_at: String
}

/// A port that a process of the session listens on: a hint, never a grant.
struct PreviewCandidate: Codable, Equatable, Sendable {
    let port: Int
    let process_name: String
    let session_id: String
}

/// `GET /api/previews`: every open grant of the agent, and the port hints of
/// the session that the query names. `reason` is an open vocabulary: an
/// unknown value still means "off".
struct PreviewsResponse: Codable, Equatable, Sendable {
    static let reasonStrictMode = "strict_mode"
    static let reasonPreviewsOff = "previews_off"
    static let reasonRelayUnsupported = "relay_unsupported"

    let enabled: Bool
    let reason: String?
    let grants: [PreviewGrant]
    let candidates: [PreviewCandidate]
}

/// The `previews.changed` event: after a grant opens or closes, and when
/// `enabled` or `reason` changes.
struct PreviewsChangedPayload: Codable, Equatable, Sendable {
    let enabled: Bool
    let reason: String?
    let grants: [PreviewGrant]
}

/// `POST /api/previews`: opens a grant for `port`, or answers the one that is open.
struct CreatePreviewRequest: Codable, Equatable, Sendable {
    let port: Int
    let session_id: String?
}

/// The "Allow previews" switch inside `AgentSettingsResponse`.
struct PreviewsSettings: Codable, Equatable, Sendable {
    let allowed: Bool
}

/// `PUT /api/agent/settings/previews`; answers the full `AgentSettingsResponse`.
/// In strict mode the agent refuses to allow previews without
/// `accept_unencrypted`: the user has seen that they are not end-to-end encrypted.
struct PreviewsSettingsRequest: Codable, Equatable, Sendable {
    let allowed: Bool
    var accept_unencrypted: Bool?
}

/// The relay's `POST /api/preview/agents/{agent}/grants/{grant}/launch`; nil `path` opens `/`.
struct PreviewLaunchRequest: Codable, Equatable, Sendable {
    let path: String?
}

/// A one-time launch link: it works once, within `expires_in` seconds. Never stored or logged.
struct PreviewLaunchResponse: Codable, Equatable, Sendable, CustomStringConvertible {
    let url: String
    let expires_in: Int

    var description: String { "PreviewLaunchResponse(url: <redacted>, expires_in: \(expires_in))" }
}
