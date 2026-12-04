import Foundation

/// URL construction ported from Android `WebSocketManager` and
/// `TokenStore.getEffectiveBaseUrl()`. All pure string manipulation — the
/// token is appended raw (never percent-encoded), matching the Kotlin
/// concatenation byte for byte.
enum RelayRouting {
    static func mapToRelayPath(_ path: String, agentId: String) -> String {
        if path.hasPrefix("ws/session/") {
            let sessionId = String(path.dropFirst("ws/session/".count))
            return "relay/ws/session/\(agentId)/\(sessionId)"
        }
        if path == "ws/events" {
            return "relay/ws/events/\(agentId)"
        }
        if path == "ws/sessions" {
            return "relay/ws/sessions/\(agentId)"
        }
        if path == "ws/autoscan" {
            return "relay/ws/autoscan/\(agentId)"
        }
        return "relay/\(path)/\(agentId)"
    }

    /// `{ws|wss}://{host}/{path}` on the relay server URL, the path taken as
    /// given: for the channels the relay hosts itself (`ws/user-events`),
    /// which are never path-rewritten. Scheme is `wss` iff the URL starts
    /// with "https".
    static func webSocketURLString(
        relayServerURL: String,
        path: String,
        token: String
    ) -> String {
        let scheme = relayServerURL.hasPrefix("https") ? "wss" : "ws"
        let host = stripHTTPScheme(relayServerURL)
        return appendToken(to: "\(scheme)://\(host)/\(path)", token: token)
    }

    /// An agent's channel: same host handling, with the path rewritten via
    /// `mapToRelayPath`.
    static func agentWebSocketURLString(
        relayServerURL: String,
        path: String,
        agentId: String?,
        token: String
    ) -> String {
        webSocketURLString(
            relayServerURL: relayServerURL,
            path: mapToRelayPath(path, agentId: agentId ?? ""),
            token: token
        )
    }

    /// `?token=` normally, `&token=` when the URL already carries a query.
    static func appendToken(to url: String, token: String) -> String {
        appendQueryItem(to: url, name: "token", value: token)
    }

    /// Append one query item, picking `?` or `&` by whether the URL already
    /// carries a query. Values are interpolated verbatim — every caller passes
    /// an already-URL-safe token (JWT, UUID).
    static func appendQueryItem(to url: String, name: String, value: String) -> String {
        let separator = url.contains("?") ? "&" : "?"
        return "\(url)\(separator)\(name)=\(value)"
    }

    /// Agent REST base: `{relay}/proxy/{agentId}`.
    static func agentRESTBaseURL(relayServerURL: String?, agentId: String?) -> String? {
        guard let relayServerURL, let agentId else { return nil }
        return "\(trimTrailingSlashes(relayServerURL))/proxy/\(agentId)"
    }

    /// One realtime channel of an agent, as `mapToRelayPath` addresses it.
    struct AgentChannel: Equatable, Sendable {
        let agentId: String
        let purpose: SecureChannelWire.Purpose
        var sessionId = ""
    }

    /// What a WebSocket URL opens, for the one decision "secure or not".
    enum WebSocketRoute: Equatable, Sendable {
        /// A channel that the relay hosts itself. It carries no agent data.
        case relayOwn
        case agent(AgentChannel)
        /// Not exactly one of the known shapes, or an ID that is not valid.
        /// Nothing is opened for it: it must never count as "not an agent".
        case malformed
    }

    private static let relayOwnChannels: Set<String> = ["user-events"]

    /// Reads a WebSocket URL strictly. Only `…/ws/user-events` is the
    /// relay's own; only the four shapes of `mapToRelayPath` with a valid
    /// agent ID (and a valid session ID) are an agent channel. Every other
    /// URL is `malformed`.
    static func webSocketRoute(of url: URL) -> WebSocketRoute {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return .malformed }
        let encoded = components.percentEncodedPath.split(separator: "/", omittingEmptySubsequences: false).dropFirst()
        var parts: [String] = []
        for part in encoded {
            guard !part.isEmpty, let decoded = part.removingPercentEncoding else { return .malformed }
            parts.append(decoded)
        }
        // The shapes are matched from the end of the path, so a path prefix of
        // the relay URL cannot move them.
        let last = Array(parts.suffix(5))
        if last.count == 5, last[0] == "relay", last[1] == "ws", last[2] == "session" {
            guard WireID.isValidAgentId(last[3]), WireID.isValidSessionId(last[4]) else { return .malformed }
            return .agent(AgentChannel(agentId: last[3], purpose: .sessionIO, sessionId: last[4]))
        }
        let four = Array(parts.suffix(4))
        if four.count == 4, four[0] == "relay", four[1] == "ws", let purpose = streamPurposes[four[2]] {
            guard WireID.isValidAgentId(four[3]) else { return .malformed }
            return .agent(AgentChannel(agentId: four[3], purpose: purpose))
        }
        let two = Array(parts.suffix(2))
        let isOwn = two.count == 2 && two[0] == "ws" && relayOwnChannels.contains(two[1])
            && !parts.dropLast(2).contains("relay")
        return isOwn ? .relayOwn : .malformed
    }

    private static let streamPurposes: [String: SecureChannelWire.Purpose] = [
        "events": .events, "sessions": .sessionsList, "autoscan": .autoscan,
    ]

    private static let relayWebSocketPrefix = "/relay/ws/"

    /// `/relay/ws/secure/{agent_id}/{purpose}` for a channel, on the host and
    /// with the query of the proto-v7 URL that addressed it, plus
    /// `session_id` for session I/O. The IDs come from `channel`.
    static func secureWebSocketURL(for channel: AgentChannel, replacing url: URL) -> URL? {
        let sessionIsRight = channel.purpose == .sessionIO
            ? WireID.isValidSessionId(channel.sessionId)
            : channel.sessionId.isEmpty
        guard WireID.isValidAgentId(channel.agentId), sessionIsRight,
              var components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let marker = components.percentEncodedPath.range(of: relayWebSocketPrefix, options: .backwards)
        else { return nil }
        let base = components.percentEncodedPath[..<marker.lowerBound]
        components.percentEncodedPath = base + securePath(agentId: channel.agentId, purpose: channel.purpose)
        if channel.purpose == .sessionIO {
            let item = "session_id=" + AgentAPI.encodeQueryValue(channel.sessionId)
            components.percentEncodedQuery = [components.percentEncodedQuery, item]
                .compactMap { $0 }
                .joined(separator: "&")
        }
        return components.url
    }

    /// The secure `requests` route of one agent on the relay server URL.
    static func secureRequestsURLString(relayServerURL: String, agentId: String, token: String) -> String? {
        guard WireID.isValidAgentId(agentId) else { return nil }
        return webSocketURLString(
            relayServerURL: relayServerURL,
            path: String(securePath(agentId: agentId, purpose: .requests).dropFirst()),
            token: token
        )
    }

    private static func securePath(agentId: String, purpose: SecureChannelWire.Purpose) -> String {
        "\(relayWebSocketPrefix)secure/\(agentId)/\(purpose.routeName)"
    }

    /// The agent that an API client talks to, as values.
    struct AgentAddress: Equatable, Sendable {
        let relayServerURL: String
        let agentId: String
    }

    /// An agent API call on the relay's HTTP proxy route.
    struct ProxyTarget: Equatable, Sendable {
        /// The relay server URL, without the `/proxy/{agent_id}` part.
        let relayServerURL: String
        let agentId: String
        /// The agent API path, percent-decoded as the proxy route passes it on.
        let path: String
        let query: [String: String]
    }

    private static let proxyPrefix = "/proxy/"
    private static let apiPrefix = "/api/"

    /// The call that `urlString` makes to the agent at `address`. The agent
    /// comes from `address`, not from the URL: the URL must start with exactly
    /// that agent's proxy route, else nil.
    static func proxyTarget(of urlString: String, for address: AgentAddress) -> ProxyTarget? {
        guard WireID.isValidAgentId(address.agentId),
              let base = agentRESTBaseURL(relayServerURL: address.relayServerURL, agentId: address.agentId),
              urlString.hasPrefix(base + "/"),
              let call = URLComponents(string: String(urlString.dropFirst(base.count))),
              let target = apiCall(call)
        else { return nil }
        return ProxyTarget(
            relayServerURL: trimTrailingSlashes(address.relayServerURL),
            agentId: address.agentId,
            path: target.path,
            query: target.query
        )
    }

    /// For a client that has only the URL: a strict read of
    /// `{relay}/proxy/{agent_id}/api/…`. nil for every other shape and for an
    /// agent ID that is not valid.
    static func proxyTarget(of url: URL) -> ProxyTarget? {
        guard var components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let marker = components.percentEncodedPath.range(of: proxyPrefix)
        else { return nil }
        let encodedPath = components.percentEncodedPath
        let rest = encodedPath[marker.upperBound...]
        guard let slash = rest.firstIndex(of: "/"),
              let agentId = rest[..<slash].removingPercentEncoding, WireID.isValidAgentId(agentId)
        else { return nil }
        var call = URLComponents()
        call.percentEncodedPath = String(rest[slash...])
        call.percentEncodedQuery = components.percentEncodedQuery
        guard let target = apiCall(call) else { return nil }
        components.percentEncodedPath = String(encodedPath[..<marker.lowerBound])
        components.query = nil
        components.fragment = nil
        guard let relay = components.string else { return nil }
        return ProxyTarget(
            relayServerURL: trimTrailingSlashes(relay), agentId: agentId, path: target.path, query: target.query
        )
    }

    private static func apiCall(_ call: URLComponents) -> (path: String, query: [String: String])? {
        guard call.percentEncodedPath.hasPrefix(apiPrefix) else { return nil }
        // Each part is decoded by itself. A part that hides a "/" or holds a
        // control character would be a different path at the agent than the
        // one this client built, so such a call has no target.
        var parts: [String] = []
        for part in call.percentEncodedPath.split(separator: "/", omittingEmptySubsequences: false) {
            guard let decoded = part.removingPercentEncoding,
                  !decoded.unicodeScalars.contains(where: { $0 == "/" || $0.properties.generalCategory == .control })
            else { return nil }
            parts.append(decoded)
        }
        let path = parts.joined(separator: "/")
        var query: [String: String] = [:]
        for item in call.queryItems ?? [] {
            query[item.name] = item.value ?? ""
        }
        return (path, query)
    }

    private static func stripHTTPScheme(_ base: String) -> String {
        var host = base
        if host.hasPrefix("https://") {
            host = String(host.dropFirst("https://".count))
        } else if host.hasPrefix("http://") {
            host = String(host.dropFirst("http://".count))
        }
        return trimTrailingSlashes(host)
    }

    static func trimTrailingSlashes(_ url: String) -> String {
        var trimmed = url
        while trimmed.hasSuffix("/") {
            trimmed.removeLast()
        }
        return trimmed
    }
}
