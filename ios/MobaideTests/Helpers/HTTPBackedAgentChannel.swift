import Foundation
@testable import Mobaide

/// The request channel of an agent for tests that script the agent's answers
/// with `StubURLProtocol`: each call that `AgentAPI` puts on the channel becomes
/// one HTTP request with the same method, path, query and body, and the access
/// token as its Bearer. The app itself sends no agent call over HTTP;
/// `AgentAPISecureRouteTests` covers that.
struct HTTPBackedAgentChannel: AgentRequestSecuring {
    let client: HTTPClient
    /// Calls to this agent go to `{relay}{path}`, with no `/proxy/{agent_id}`.
    var bareAgentId: String?

    func route(agentId: String) -> AgentRequestRoute { .channel }

    func newRequestId() -> String { UUID().uuidString }

    func send(
        _ request: AgentChannelRequest,
        agentId: String,
        relayServerURL: String,
        token: String
    ) async throws -> AgentChannelResponse {
        let base = agentId == bareAgentId
            ? relayServerURL
            : RelayRouting.agentRESTBaseURL(relayServerURL: relayServerURL, agentId: agentId)
        let path = request.path.split(separator: "/", omittingEmptySubsequences: false)
            .map { AgentAPI.encodePathSegment(String($0)).replacingOccurrences(of: "%3A", with: ":") }
            .joined(separator: "/")
        // The channel carries the query as a JSON object, so its order is not kept.
        let query = request.query.sorted { $0.key < $1.key }
            .map { "\($0.key)=\(AgentAPI.encodeQueryValue($0.value))" }
            .joined(separator: "&")
        var http = URLRequest(url: URL(string: base + path + (query.isEmpty ? "" : "?" + query))!)
        http.httpMethod = request.method
        http.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        if let body = request.body {
            http.httpBody = body
            http.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, response) = try await client.send(http)
        // The relay refuses a token before the channel opens.
        guard response.statusCode != 401 else { throw SecureRequestError.tokenRejected }
        return AgentChannelResponse(status: response.statusCode, body: data)
    }
}

extension AgentAPI {
    /// The API of an agent whose calls end at `client`. A `baseURL` of the form
    /// `{relay}/proxy/{agent_id}` names the agent; another one stands for the
    /// agent itself, so a call goes to `{baseURL}/api/…`.
    init(
        baseURL: @escaping @Sendable () async -> String?,
        tokens: any AgentTokenProviding,
        client: HTTPClient = HTTPClient()
    ) {
        let bareAgentId = "agent-without-proxy"
        self.init(
            agent: {
                guard let base = await baseURL() else { return nil }
                let parts = base.components(separatedBy: "/proxy/")
                return RelayRouting.AgentAddress(
                    relayServerURL: parts[0], agentId: parts.count == 2 ? parts[1] : bareAgentId
                )
            },
            tokens: tokens,
            secure: HTTPBackedAgentChannel(client: client, bareAgentId: bareAgentId)
        )
    }
}
