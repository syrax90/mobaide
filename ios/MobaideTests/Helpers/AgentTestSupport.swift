import Foundation
import XCTest
@testable import Mobaide

/// Fully-wired agent/templates/devices stack over `StubURLProtocol` +
/// `SessionHarness`, plus an isolated `TrustKeyPinning` and `DeviceIdentityStore`.
/// Call `StubURLProtocol.reset()` in `setUp` before constructing one.
@MainActor
struct AgentHarness {
    let session: SessionHarness
    let centralAPI: CentralAPI
    let connectionStore: ConnectionStore
    let agentRepository: AgentRepository
    let templatesRepository: TemplatesRepository
    let shortcutsRepository: ShortcutsRepository
    let customAgentTypesRepository: CustomAgentTypesRepository
    let deviceRepository: DeviceRepository
    let authRepository: AuthRepository
    let deviceIdentityStore: DeviceIdentityStore
    let trustKeyPinning: TrustKeyPinning
    let router: Router

    init(session: SessionHarness = SessionHarness(userLoggedIn: true)) {
        self.session = session
        let client = HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
        let centralAPI = CentralAPI(
            centralServerURL: "https://central.example.com",
            sessionInvalidator: SessionInvalidatorAdapter(sessionManager: session.sessionManager),
            client: client
        )
        self.centralAPI = centralAPI
        let connectionStore = session.connectionStore
        self.connectionStore = connectionStore
        agentRepository = AgentRepository(centralAPI: centralAPI, userIdentityStore: session.userIdentityStore)
        templatesRepository = TemplatesRepository(centralAPI: centralAPI, userIdentityStore: session.userIdentityStore)
        shortcutsRepository = ShortcutsRepository(centralAPI: centralAPI, userIdentityStore: session.userIdentityStore)
        customAgentTypesRepository = CustomAgentTypesRepository(centralAPI: centralAPI, userIdentityStore: session.userIdentityStore)
        deviceRepository = DeviceRepository(centralAPI: centralAPI, userIdentityStore: session.userIdentityStore)
        authRepository = AuthRepository(
            centralAPI: centralAPI,
            tokenStore: session.tokenStore,
            userIdentityStore: session.userIdentityStore,
            sessionManager: session.sessionManager,
            connectionStore: connectionStore
        )
        deviceIdentityStore = DeviceIdentityStore(keychain: InMemoryKeychainStore())
        trustKeyPinning = TrustKeyPinning(defaults: UserDefaults(suiteName: "agent-test-\(UUID().uuidString)")!)
        router = Router()
    }

    func makeAgentListModel(
        secureChannelStatus: SecureChannelStatus? = nil,
        orderUninstall: (@Sendable (_ agentId: String) async throws -> Void)? = nil,
        sleeper: any Sleeper = ManualSleeper(),
        now: @escaping @Sendable () -> Date = { Date(timeIntervalSince1970: 1000) }
    ) -> AgentListModel {
        AgentListModel(
            agentRepository: agentRepository,
            authRepository: authRepository,
            trustKeyPinning: trustKeyPinning,
            deviceIdentityStore: deviceIdentityStore,
            tokenStore: session.tokenStore,
            router: router,
            secureChannelStatus: secureChannelStatus,
            orderUninstall: orderUninstall,
            sleeper: sleeper,
            now: now
        )
    }
}

/// Small TemplateDto builder for repository/model tests.
func makeTemplate(
    id: String,
    name: String,
    body: String = "echo hi",
    favorite: Bool = false,
    version: Int = 1
) -> TemplateDto {
    TemplateDto(
        template_id: id,
        name: name,
        body: body,
        is_favorite: favorite,
        last_used_at: nil,
        created_at: "t",
        updated_at: "t",
        version: version
    )
}

/// Small CustomAgentTypeDto builder using the canonical cross-platform fixture
/// values (id `ab12cd34ef56`, name "Aider", command "aider --model sonnet").
func makeCustomAgentType(
    id: String = "ab12cd34ef56",
    name: String = "Aider",
    command: String = "aider --model sonnet",
    createdAt: String = "2026-07-28T12:00:00Z",
    updatedAt: String = "2026-07-28T12:00:00Z"
) -> CustomAgentTypeDto {
    CustomAgentTypeDto(
        id: id,
        name: name,
        command: command,
        created_at: createdAt,
        updated_at: updatedAt
    )
}

extension CustomAgentTypesRepository {
    /// Connected to the computer `agent-1`, whose API answers from `StubURLProtocol`.
    convenience init(centralAPI: CentralAPI, userIdentityStore: UserIdentityStore) {
        self.init(
            centralAPI: centralAPI,
            userIdentityStore: userIdentityStore,
            agentAPI: AgentAPI(
                baseURL: { "http://agent.example.com" },
                tokens: FakeAgentTokens(),
                client: HTTPClient(session: HTTPClient.makeSession(protocolClasses: [StubURLProtocol.self]))
            ),
            connectedAgentId: { "agent-1" }
        )
    }

    /// The connected computer sends its own list, as in the first snapshot of
    /// its events channel. Call it one time for each repository.
    func receiveList(_ types: [CustomAgentTypeDto]) async {
        let (events, sink) = AsyncStream.makeStream(of: AgentEvent.self)
        start(agentEvents: events, authStates: AsyncStream { $0.finish() })
        sink.yield(.customAgentTypesChanged(CustomAgentTypesResponse(types: types)))
        let deadline = ContinuousClock.now.advanced(by: .seconds(5))
        while !isAgentLocal || currentTypes != types, ContinuousClock.now < deadline {
            try? await Task.sleep(for: .milliseconds(1))
        }
    }
}

extension XCTestCase {
    /// Poll a condition on the main actor until it holds or the timeout lapses.
    /// Used to await async model work driven through real (stubbed) URLSession.
    @MainActor
    func waitUntil(timeout: Duration = .seconds(3), _ condition: () -> Bool) async {
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: timeout)
        while !condition() {
            if clock.now >= deadline { return }
            try? await Task.sleep(for: .milliseconds(2))
        }
    }
}
