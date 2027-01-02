import Foundation

/// The relay's own preview routes (Android `PreviewRelayApi`). They are not
/// calls to the agent, so they go to the relay over HTTPS and never take the
/// request channel.
struct PreviewRelayAPI: Sendable {
    /// The connected agent, read again for each call.
    let agent: @Sendable () async -> RelayRouting.AgentAddress?
    let tokens: any AgentTokenProviding
    var client = HTTPClient()

    /// `capabilities.preview` of this answer says whether the relay offers
    /// previews. Public, so it goes without a token.
    func getVersion() async throws -> VersionInfoResponse {
        guard let address = await agent(), let url = Self.url("/api/version", of: address) else {
            throw AgentURLNotConfiguredError()
        }
        return try Self.decoded(await client.send(URLRequest(url: url)))
    }

    /// A one-time launch link for this device, with the token of the agent.
    /// The link works once, for 60 s: never store or log it.
    func launch(grantId: String, path: String?) async throws -> PreviewLaunchResponse {
        guard let address = await agent(), WireID.isValidAgentId(address.agentId),
              let url = Self.url(
                  "/api/preview/agents/\(AgentAPI.encodePathSegment(address.agentId))"
                      + "/grants/\(AgentAPI.encodePathSegment(grantId))/launch",
                  of: address
              )
        else {
            throw AgentURLNotConfiguredError()
        }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.httpBody = try WireJSON.encoder().encode(PreviewLaunchRequest(path: path))
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        return try Self.decoded(await authorizedSend(request))
    }

    private static func url(_ path: String, of address: RelayRouting.AgentAddress) -> URL? {
        URL(string: RelayRouting.trimTrailingSlashes(address.relayServerURL) + path)
    }

    private static func decoded<T: Decodable>(_ answer: (data: Data, response: HTTPURLResponse)) throws -> T {
        guard (200...299).contains(answer.response.statusCode) else {
            throw APIError(code: answer.response.statusCode, errorBody: String(decoding: answer.data, as: UTF8.self))
        }
        return try WireJSON.decoder().decode(T.self, from: answer.data)
    }

    /// A `401` gets one refresh and one retry, unless the token was just refreshed.
    private func authorizedSend(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let expired = APIError(code: 401, errorBody: AgentAPI.sessionExpiredBody)
        guard let token = await tokens.validToken() else { throw expired }
        var authorized = request
        authorized.setValue("Bearer \(token.value)", forHTTPHeaderField: "Authorization")
        let (data, response) = try await client.send(authorized)
        guard response.statusCode == 401, !token.justRefreshed else { return (data, response) }
        guard let refreshed = await tokens.refreshedToken() else { throw expired }
        authorized.setValue("Bearer \(refreshed)", forHTTPHeaderField: "Authorization")
        return try await client.send(authorized)
    }
}
