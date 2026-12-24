import Foundation

/// URL construction, as in Android `WebSocketManager`. All pure string
/// manipulation — the token is appended raw (never percent-encoded), matching
/// the Kotlin concatenation byte for byte.
enum RelayRouting {
    /// `{ws|wss}://{host}/{path}` on the relay server URL, the path taken as
    /// given, for example `ws/user-events`. Scheme is `wss` iff the URL starts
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

    /// The secure route of one realtime channel of an agent:
    /// `/relay/ws/secure/{agent_id}/{purpose}`, plus `session_id` for session
    /// I/O. nil for an ID that is not valid.
    static func agentWebSocketURLString(relayServerURL: String, channel: AgentChannel, token: String) -> String? {
        let sessionIsRight = channel.purpose == .sessionIO
            ? WireID.isValidSessionId(channel.sessionId)
            : channel.sessionId.isEmpty
        guard WireID.isValidAgentId(channel.agentId), sessionIsRight else { return nil }
        let url = webSocketURLString(
            relayServerURL: relayServerURL,
            path: "relay/ws/secure/\(channel.agentId)/\(channel.purpose.routeName)",
            token: token
        )
        guard channel.purpose == .sessionIO else { return url }
        return appendQueryItem(to: url, name: "session_id", value: AgentAPI.encodeQueryValue(channel.sessionId))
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

    /// The base of the internal address of an agent API call: `{relay}/proxy/{agentId}`.
    static func agentRESTBaseURL(relayServerURL: String, agentId: String) -> String {
        "\(trimTrailingSlashes(relayServerURL))/proxy/\(agentId)"
    }

    /// One channel of an agent on the secure route.
    struct AgentChannel: Equatable, Sendable {
        let agentId: String
        let purpose: SecureChannelWire.Purpose
        var sessionId = ""
    }

    /// What a WebSocket URL opens.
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
    /// relay's own; only the shape of `agentWebSocketURLString` with a valid
    /// agent ID (and a valid session ID) is an agent channel. Every other URL
    /// is `malformed`.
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
        if last.count == 5, last[0] == "relay", last[1] == "ws", last[2] == "secure",
           let purpose = channelPurposes[last[4]] {
            guard WireID.isValidAgentId(last[3]) else { return .malformed }
            let sessions = (components.queryItems ?? []).filter { $0.name == "session_id" }
            guard purpose == .sessionIO else {
                return sessions.isEmpty ? .agent(AgentChannel(agentId: last[3], purpose: purpose)) : .malformed
            }
            guard sessions.count == 1, let sessionId = sessions[0].value, WireID.isValidSessionId(sessionId) else {
                return .malformed
            }
            return .agent(AgentChannel(agentId: last[3], purpose: .sessionIO, sessionId: sessionId))
        }
        let two = Array(parts.suffix(2))
        let isOwn = two.count == 2 && two[0] == "ws" && relayOwnChannels.contains(two[1])
            && !parts.dropLast(2).contains("relay")
        return isOwn ? .relayOwn : .malformed
    }

    private static let channelPurposes = Dictionary(
        uniqueKeysWithValues: [SecureChannelWire.Purpose.sessionIO, .sessionsList, .events, .autoscan, .requests]
            .map { ($0.routeName, $0) }
    )

    /// The agent that an API client talks to, as values.
    struct AgentAddress: Equatable, Sendable {
        let relayServerURL: String
        let agentId: String
    }

    /// An agent API call, read from its internal address.
    struct ProxyTarget: Equatable, Sendable {
        /// The relay server URL, without the `/proxy/{agent_id}` part.
        let relayServerURL: String
        let agentId: String
        /// The agent API path, percent-decoded.
        let path: String
        let query: [String: String]
    }

    private static let apiPrefix = "/api/"

    /// The call that `urlString` makes to the agent at `address`. The agent
    /// comes from `address`, not from the URL: the URL must start with exactly
    /// that agent's base, else nil.
    static func proxyTarget(of urlString: String, for address: AgentAddress) -> ProxyTarget? {
        let base = agentRESTBaseURL(relayServerURL: address.relayServerURL, agentId: address.agentId)
        guard WireID.isValidAgentId(address.agentId),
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
