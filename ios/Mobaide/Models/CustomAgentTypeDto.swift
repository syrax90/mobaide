import Foundation

/// Account-scoped custom AI agent type (proto-v7). `id` is 12 lowercase hex
/// chars; the session-kind wire string for this type is `"custom_" + id`.
struct CustomAgentTypeDto: Codable, Equatable, Sendable, Identifiable {
    let id: String
    let name: String
    let command: String
    let created_at: String
    let updated_at: String
}

struct CreateCustomAgentTypeRequest: Codable, Equatable, Sendable {
    let name: String
    let command: String
}

/// PATCH body: omitted fields stay unchanged server-side. The synthesized
/// encoder drops nil fields (`encodeIfPresent`) — `{"name": null}`, blank
/// values, and `{}` are all rejected with 422; there is no
/// empty-string-clears form (unlike shortcut rename).
struct UpdateCustomAgentTypeRequest: Codable, Equatable, Sendable {
    let name: String?
    let command: String?

    init(name: String? = nil, command: String? = nil) {
        self.name = name
        self.command = command
    }
}

/// `GET /api/custom-agent-types` on an agent with
/// `capabilities.custom_agent_types.local`, and the payload of its
/// `custom_agent_types.changed` event: the types of that computer only.
struct CustomAgentTypesResponse: Codable, Equatable, Sendable {
    let types: [CustomAgentTypeDto]
    /// The one-time import of the account list ran on this computer, or the
    /// user skipped it.
    let import_done: Bool
}

/// One type of the account list, copied to an agent with its `id`, so saved
/// shortcuts and the mode order of that kind follow it.
struct CustomAgentTypeImportItem: Codable, Equatable, Sendable {
    let id: String
    let name: String
    let command: String
}

/// `POST /api/custom-agent-types/import` on the agent. An empty list is a skip.
struct CustomAgentTypeImportRequest: Codable, Equatable, Sendable {
    let types: [CustomAgentTypeImportItem]
}

/// A type that the agent did not import: `exists`, `name_taken`, `limit`
/// or `invalid` (an unknown reason stays as it came).
struct CustomAgentTypeImportSkip: Codable, Equatable, Sendable {
    let id: String
    let reason: String
}

/// The answer of the import: the list of the computer after it, and what
/// became of each type that was sent.
struct CustomAgentTypeImportResponse: Codable, Equatable, Sendable {
    let types: [CustomAgentTypeDto]
    let import_done: Bool
    let imported: [String]
    let skipped: [CustomAgentTypeImportSkip]
}

/// Payload of `custom_type.deleted` — the key is `id`, not `type_id`.
struct CustomTypeDeletedPayload: Codable, Equatable, Sendable {
    let id: String
}

/// The account's order of the create-session mode picker's cards — the body
/// of `GET`/`PUT /api/session-mode-order` and of the
/// `session_mode_order.updated` push. `order` lists mode ids top to bottom
/// (`claude`, `codex`, `antigravity`, `opencode`, `copilot`, `cursor`, `junie`, `pi`, `auto_scan`, `shell`,
/// `custom_<id>`); empty means the default order. `version` grows on every change, so an
/// older snapshot is dropped.
struct SessionModeOrderDto: Codable, Equatable, Sendable {
    let order: [String]
    let version: Int
    let updated_at: String?

    static let empty = SessionModeOrderDto(order: [], version: 0, updated_at: nil)
}

/// PUT body: replaces the whole order.
struct UpdateSessionModeOrderRequest: Codable, Equatable, Sendable {
    let order: [String]
}
