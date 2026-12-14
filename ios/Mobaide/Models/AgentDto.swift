import Foundation

struct AgentSummaryResponse: Codable, Equatable, Sendable {
    let agent_id: String
    let name: String
    let online: Bool
    let created_at: String
    let last_seen_at: String?
    /// The build that last connected can uninstall itself when removed.
    let supports_uninstall: Bool
    /// The agent takes device orders (add and remove). False: it cannot read
    /// one, now or later, so none is sent or queued to it.
    let supports_device_orders: Bool
    /// The agent reads approval tickets: an approval needs no add order to it.
    let supports_approval_tickets: Bool
    /// A hint from the relay: 8 or higher means that the computer can use the
    /// secure channel. It only selects the text that the app shows.
    let agent_protocol_version: Int?
    /// A hint from the relay that the computer is in strict mode. A device with
    /// no pin opens no plaintext connection to it; a pin wins over it.
    let strict_mode: Bool

    init(
        agent_id: String,
        name: String,
        online: Bool,
        created_at: String,
        last_seen_at: String?,
        supports_uninstall: Bool = false,
        supports_device_orders: Bool = false,
        supports_approval_tickets: Bool = false,
        agent_protocol_version: Int? = nil,
        strict_mode: Bool = false
    ) {
        self.agent_id = agent_id
        self.name = name
        self.online = online
        self.created_at = created_at
        self.last_seen_at = last_seen_at
        self.supports_uninstall = supports_uninstall
        self.supports_device_orders = supports_device_orders
        self.supports_approval_tickets = supports_approval_tickets
        self.agent_protocol_version = agent_protocol_version
        self.strict_mode = strict_mode
    }
}

extension AgentSummaryResponse {
    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        agent_id = try container.decode(String.self, forKey: .agent_id)
        name = try container.decode(String.self, forKey: .name)
        online = try container.decode(Bool.self, forKey: .online)
        created_at = try container.decode(String.self, forKey: .created_at)
        last_seen_at = try container.decodeIfPresent(String.self, forKey: .last_seen_at)
        supports_uninstall = try container.decodeIfPresent(Bool.self, forKey: .supports_uninstall) ?? false
        supports_device_orders = try container.decodeIfPresent(Bool.self, forKey: .supports_device_orders) ?? false
        supports_approval_tickets =
            try container.decodeIfPresent(Bool.self, forKey: .supports_approval_tickets) ?? false
        agent_protocol_version = try container.decodeIfPresent(Int.self, forKey: .agent_protocol_version)
        strict_mode = try container.decodeIfPresent(Bool.self, forKey: .strict_mode) ?? false
    }

    /// The same agent with a new online flag, protocol version and strict mode
    /// hint. Every other stored field is copied, so a status event drops no capability.
    func with(online: Bool, agentProtocolVersion: Int?, strictMode: Bool) -> AgentSummaryResponse {
        AgentSummaryResponse(
            agent_id: agent_id,
            name: name,
            online: online,
            created_at: created_at,
            last_seen_at: last_seen_at,
            supports_uninstall: supports_uninstall,
            supports_device_orders: supports_device_orders,
            supports_approval_tickets: supports_approval_tickets,
            agent_protocol_version: agentProtocolVersion,
            strict_mode: strictMode
        )
    }
}

/// Body of `PUT /api/agents/order`: every agent of the account, first to last.
struct AgentOrderRequest: Codable, Equatable, Sendable {
    let agent_ids: [String]
}

/// `agent_order.updated`: every agent of the account in the user's new order.
struct AgentOrderUpdatedPayload: Codable, Equatable, Sendable {
    let agent_ids: [String]
}

struct CreateAgentRequest: Codable, Equatable, Sendable {
    let name: String
}

/// Carries the raw token returned once on agent creation.
struct CreateAgentResponse: Codable, Equatable, Sendable {
    let agent_id: String
    let name: String
    let token: String
}

/// Carries the new raw token issued after credential rotation.
struct ReRegisterAgentResponse: Codable, Equatable, Sendable {
    let agent_id: String
    let token: String
}

struct MobileTokenResponse: Codable, Equatable, Sendable {
    let access_token: String
    let refresh_token: String
    let token_type: String

    init(access_token: String, refresh_token: String, token_type: String = "bearer") {
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.token_type = token_type
    }
}

extension MobileTokenResponse {
    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        access_token = try container.decode(String.self, forKey: .access_token)
        refresh_token = try container.decode(String.self, forKey: .refresh_token)
        token_type = try container.decodeIfPresent(String.self, forKey: .token_type) ?? "bearer"
    }
}

struct MobileTokenRequest: Codable, Equatable, Sendable {
    let mobile_device_id: String
    let mobile_device_name: String?
    let platform: String?

    init(
        mobile_device_id: String,
        mobile_device_name: String? = nil,
        platform: String? = nil
    ) {
        self.mobile_device_id = mobile_device_id
        self.mobile_device_name = mobile_device_name
        self.platform = platform
    }
}
