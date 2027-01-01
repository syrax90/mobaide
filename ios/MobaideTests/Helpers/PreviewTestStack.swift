import Foundation
@testable import Mobaide

/// A `PreviewRepository` on stubbed HTTP (`StubURLProtocol`, answered in
/// order) and a fake agent events socket, for the repository and the sheet
/// model tests.
@MainActor
struct PreviewTestStack {
    nonisolated static let agentId = "agent-1"
    nonisolated static let proxy = "https://relay.test/proxy/agent-1"

    /// The connected agent as the app reads it, changeable mid-test.
    final class AddressBox: @unchecked Sendable {
        private let lock = NSLock()
        private var stored: RelayRouting.AgentAddress?

        init(_ address: RelayRouting.AgentAddress?) {
            stored = address
        }

        var address: RelayRouting.AgentAddress? {
            get { lock.withLock { stored } }
            set { lock.withLock { stored = newValue } }
        }
    }

    let repository: PreviewRepository
    let agentAPI: AgentAPI
    let bus: AgentEventBus
    let factory: FakeWebSocketTransportFactory
    let session: SessionHarness
    let address: AddressBox

    init() {
        session = SessionHarness(userLoggedIn: true, agentConnected: true)
        factory = FakeWebSocketTransportFactory()
        bus = AgentEventBus(
            webSocketFactory: WebSocketCoreFactory.live(transportFactory: factory, sleeper: RecordingSleeper()),
            sessionManager: session.sessionManager,
            tokenStore: session.tokenStore
        )
        let address = AddressBox(RelayRouting.AgentAddress(relayServerURL: "https://relay.test", agentId: Self.agentId))
        self.address = address
        let client = HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        agentAPI = AgentAPI(
            agent: { address.address },
            tokens: FakeAgentTokens(),
            secure: HTTPBackedAgentChannel(client: client)
        )
        repository = PreviewRepository(
            agentAPI: agentAPI,
            relayAPI: PreviewRelayAPI(agent: agentAPI.agent, tokens: agentAPI.tokens, client: client),
            agentEventBus: bus,
            sessionManager: session.sessionManager
        )
    }

    /// Starts the repository and the bus and opens the events socket.
    func connectedEvents() async throws -> FakeWebSocketConnection {
        repository.start()
        await bus.start()
        let connection = try await factory.connection(1)
        connection.emit(.opened)
        return connection
    }

    nonisolated static func grant(_ id: String, port: Int) -> PreviewGrant {
        PreviewGrant(
            id: id,
            port: port,
            session_id: "s1",
            created_at: "2026-12-15T10:00:00Z",
            last_used_at: nil,
            expires_at: "2026-12-15T12:00:00Z"
        )
    }

    nonisolated static func json(_ value: some Encodable) throws -> String {
        String(decoding: try WireJSON.encoder().encode(value), as: UTF8.self)
    }

    nonisolated static func changedEnvelope(_ payload: PreviewsChangedPayload) throws -> String {
        #"{"type":"previews.changed","payload":\#(try json(payload))}"#
    }

    nonisolated static func versionJSON(capabilities: String) -> String {
        #"{"name":"mobaide","server_version":"1.4.0","protocol_versions":[8],"min_client_version":6,"capabilities":\#(capabilities)}"#
    }
}
