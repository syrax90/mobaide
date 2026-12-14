import Foundation
import Observation

/// What the sessions panel knows about one agent other than the connected
/// one, from that agent's own `ws/events` channel.
struct OtherAgentState: Equatable, Sendable {
    /// The socket is open; false while it connects or waits to reconnect.
    var connected = false
    /// `sessions` is the agent's own snapshot from the socket now open (the
    /// rule of `SessionRepository.sessionsSynced`): a list left over from a
    /// dropped socket can show sessions the agent lost.
    var synced = false
    var sessions: [SessionResponse] = []
    var workspaces: [WorkspaceInfo] = []
    /// Counts the workspace snapshots the socket pushed (see
    /// `OtherAgentChannels.reorderWorkspaces`).
    var workspaceSnapshots = 0
}

/// A hold on one agent's channel; `release()` ends it, and so does dropping it.
@MainActor
final class OtherAgentHold {
    let agentId: String
    private weak var owner: OtherAgentChannels?
    private var released = false

    fileprivate init(agentId: String, owner: OtherAgentChannels) {
        self.agentId = agentId
        self.owner = owner
    }

    func release() {
        guard !released else { return }
        released = true
        owner?.release(agentId)
    }

    isolated deinit {
        release()
    }
}

/// The `ws/events` channels of the account's online agents other than the
/// connected one, so the sessions panel lists their sessions without an agent
/// switch (web `OnlineAgentChannels`).
///
/// The app's token, bus and caches serve the connected agent only: the relay
/// refuses that token for any other agent. So each channel here uses a token
/// minted for its own agent, the call an agent switch makes, and keeps it in
/// memory: written to `TokenStore`, it would change the connected agent. A
/// channel never signs the user out and never reports an incompatible server:
/// what it learns concerns an agent the user is not on.
///
/// Holds are counted. The socket opens on the first `acquire` and closes
/// `linger` after the last release, so reopening the panel, or a same-agent
/// session switch that rebuilds the screen, keeps the socket.
@MainActor
@Observable
final class OtherAgentChannels {
    static let linger: Duration = .seconds(30)
    /// A cached token is minted again this long before its `exp`.
    static let tokenRenewMargin: TimeInterval = 60
    static let initialRestartDelay: Duration = .seconds(1)
    static let maxRestartDelay: Duration = .seconds(30)

    /// Keyed by agent id; present while the agent is held or lingering.
    private(set) var states: [String: OtherAgentState] = [:]

    @MainActor
    private final class Channel {
        let generation: Int
        let core: WebSocketCore
        var connectTask: Task<Void, Never>?
        var consumeTask: Task<Void, Never>?
        var restartTask: Task<Void, Never>?
        var restartDelay: Duration

        init(generation: Int, core: WebSocketCore, restartDelay: Duration) {
            self.generation = generation
            self.core = core
            self.restartDelay = restartDelay
        }
    }

    private struct CachedToken {
        let value: String
        /// nil: the token has no `exp`, so it is kept.
        let renewAt: Date?
    }

    @ObservationIgnored private let webSocketFactory: WebSocketCoreFactory
    @ObservationIgnored private let authStates: @Sendable () -> AsyncStream<AuthState>
    @ObservationIgnored private let isAuthenticated: @Sendable () async -> Bool
    @ObservationIgnored private let relayServerURL: @Sendable () -> String
    @ObservationIgnored private let mintToken: @Sendable (_ agentId: String) async throws -> String
    @ObservationIgnored private let client: HTTPClient
    @ObservationIgnored private let secure: (any AgentRequestSecuring)?
    @ObservationIgnored private let blockMessageOf: @MainActor (_ agentId: String) -> String?
    @ObservationIgnored private let sleeper: any Sleeper
    @ObservationIgnored private let now: @Sendable () -> Date

    @ObservationIgnored private var holdCounts: [String: Int] = [:]
    @ObservationIgnored private var channels: [String: Channel] = [:]
    @ObservationIgnored private var closeTasks: [String: Task<Void, Never>] = [:]
    @ObservationIgnored private var tokens: [String: CachedToken] = [:]
    @ObservationIgnored private var mints: [String: Task<String, any Error>] = [:]
    /// Bumped at sign-out, so a mint that was in flight never fills the cache
    /// of the next account.
    @ObservationIgnored private var accountEpoch = 0
    @ObservationIgnored private var nextGeneration = 0
    @ObservationIgnored private var fullyConnected = false
    @ObservationIgnored private var authTask: Task<Void, Never>?

    init(
        webSocketFactory: WebSocketCoreFactory,
        authStates: @escaping @Sendable () -> AsyncStream<AuthState>,
        isAuthenticated: @escaping @Sendable () async -> Bool,
        relayServerURL: @escaping @Sendable () -> String,
        mintToken: @escaping @Sendable (_ agentId: String) async throws -> String,
        client: HTTPClient = HTTPClient(),
        secure: (any AgentRequestSecuring)? = nil,
        blockMessage: @escaping @MainActor (_ agentId: String) -> String? = { _ in nil },
        sleeper: any Sleeper = ContinuousSleeper(),
        now: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.webSocketFactory = webSocketFactory
        self.authStates = authStates
        self.isAuthenticated = isAuthenticated
        self.relayServerURL = relayServerURL
        self.mintToken = mintToken
        self.client = client
        self.secure = secure
        self.blockMessageOf = blockMessage
        self.sleeper = sleeper
        self.now = now
    }

    /// Idempotent. Channels run only while `fullyConnected`: every other auth
    /// state closes them, and a sign-out also forgets the minted tokens.
    func start() {
        guard authTask == nil else { return }
        let stream = authStates()
        authTask = Task { [weak self] in
            for await state in stream {
                self?.apply(authState: state)
            }
        }
    }

    /// Holds the agent's channel until the returned hold is released. nil for
    /// an agent id that is not valid: nothing is opened for it.
    func acquire(_ agentId: String) -> OtherAgentHold? {
        guard WireID.isValidAgentId(agentId) else { return nil }
        holdCounts[agentId, default: 0] += 1
        closeTasks.removeValue(forKey: agentId)?.cancel()
        open(agentId)
        return OtherAgentHold(agentId: agentId, owner: self)
    }

    /// After a resume from the background. A socket that was open when the
    /// app was suspended can be dead without knowing it, and its list stale,
    /// so each held agent gets a new socket, as the connected bus does
    /// (`forceReconnect()`). A lingering channel closes now: a new hold opens
    /// a new socket anyway.
    func reconnectAll() {
        for agentId in Array(channels.keys) {
            close(agentId)
        }
        for agentId in holdCounts.keys {
            open(agentId)
        }
    }

    /// How many holders keep the agent's channel.
    func holderCount(_ agentId: String) -> Int {
        holdCounts[agentId] ?? 0
    }

    /// Why no connection to the agent can open, when its secure channel state
    /// blocks it. Any agent of the account, the connected one included.
    func blockMessage(for agentId: String) -> String? {
        blockMessageOf(agentId)
    }

    /// Stops a session on that agent through the path that honours its
    /// secure channel. A 404 means the session is already gone, so it counts
    /// as stopped. The row leaves through the agent's push.
    func stopSession(agentId: String, sessionId: String, force: Bool, removeWorktree: Bool) async throws {
        let api = try await agentAPI(for: agentId)
        do {
            try await api.deleteSession(sessionId: sessionId, force: force, removeWorktree: removeWorktree)
        } catch let error as APIError where error.code == 404 {}
    }

    /// Saves the whole workspace order of that agent (`PATCH
    /// /api/projects/order`) the way `stopSession` reaches it. The answer, the
    /// agent's re-sorted list, goes into its open channel's state at once
    /// rather than waiting for the `projects.changed` echo, unless a snapshot
    /// landed meanwhile: it may be newer, and the save's own echo follows.
    @discardableResult
    func reorderWorkspaces(agentId: String, names: [String]) async throws -> [WorkspaceInfo] {
        let before = states[agentId]?.workspaceSnapshots
        let api = try await agentAPI(for: agentId)
        let saved = try await api.reorderWorkspaces(WorkspaceOrderRequest(names: names))
        if let state = states[agentId], state.workspaceSnapshots == before {
            update(agentId) { $0.workspaces = saved }
        }
        return saved
    }

    /// The API of another agent, on the path that honours its secure channel.
    private func agentAPI(for agentId: String) async throws -> AgentAPI {
        guard WireID.isValidAgentId(agentId) else {
            throw APIError(code: -1, errorBody: "This agent ID is not valid")
        }
        // Up front, so a failed mint surfaces as itself rather than as the
        // bare 401 that a token provider can only answer with.
        _ = try await token(for: agentId)
        let relay = relayServerURL()
        return AgentAPI(
            agent: { RelayRouting.AgentAddress(relayServerURL: relay, agentId: agentId) },
            tokens: ChannelTokens(channels: self, agentId: agentId),
            client: client,
            secure: secure
        )
    }

    // MARK: - Holds

    fileprivate func release(_ agentId: String) {
        guard let count = holdCounts[agentId] else { return }
        guard count == 1 else {
            holdCounts[agentId] = count - 1
            return
        }
        holdCounts[agentId] = nil
        guard channels[agentId] != nil else {
            states[agentId] = nil
            return
        }
        closeTasks[agentId] = Task { [weak self, sleeper] in
            do {
                try await sleeper.sleep(for: Self.linger)
            } catch {
                return
            }
            self?.lingerEnded(agentId)
        }
    }

    private func lingerEnded(_ agentId: String) {
        guard holdCounts[agentId] == nil else { return }
        close(agentId)
    }

    private func apply(authState state: AuthState) {
        if state == .unauthenticated {
            accountEpoch += 1
            tokens = [:]
        }
        fullyConnected = state == .fullyConnected
        if fullyConnected {
            for agentId in holdCounts.keys {
                open(agentId)
            }
        } else {
            for agentId in Set(channels.keys).union(closeTasks.keys) {
                close(agentId)
            }
        }
    }

    // MARK: - Channels

    private func open(_ agentId: String, restartDelay: Duration = OtherAgentChannels.initialRestartDelay) {
        guard fullyConnected, channels[agentId] == nil else { return }
        nextGeneration += 1
        let generation = nextGeneration
        let core = webSocketFactory.make(
            { [weak self] in await self?.eventsURL(agentId, generation: generation) },
            isAuthenticated
        )
        let channel = Channel(generation: generation, core: core, restartDelay: restartDelay)
        channels[agentId] = channel
        if states[agentId] == nil {
            states[agentId] = OtherAgentState()
        }
        channel.consumeTask = Task { [weak self] in
            for await event in core.events {
                self?.handle(event, agentId: agentId, generation: generation)
            }
        }
        channel.connectTask = Task { await core.connect() }
    }

    private func close(_ agentId: String) {
        closeTasks.removeValue(forKey: agentId)?.cancel()
        if let channel = channels.removeValue(forKey: agentId) {
            teardown(channel)
        }
        states[agentId] = nil
    }

    private func teardown(_ channel: Channel) {
        channel.connectTask?.cancel()
        channel.consumeTask?.cancel()
        channel.restartTask?.cancel()
        let core = channel.core
        Task { await core.disconnect() }
    }

    /// Re-read on every connect attempt, so an expiring token is minted again
    /// before the socket needs it. The same address as the connected bus: the
    /// transport factory picks the secure route from it, or opens nothing.
    private func eventsURL(_ agentId: String, generation: Int) async -> String? {
        guard fullyConnected, channels[agentId]?.generation == generation else { return nil }
        let token: String
        do {
            token = try await self.token(for: agentId).value
        } catch {
            // The core gives up on an address it cannot build, so the retry is
            // this channel's own: a new socket after a backoff.
            scheduleRestart(agentId, generation: generation)
            return nil
        }
        guard fullyConnected, channels[agentId]?.generation == generation else { return nil }
        return RelayRouting.agentWebSocketURLString(
            relayServerURL: relayServerURL(),
            path: "ws/events",
            agentId: agentId,
            token: token
        )
    }

    private func handle(_ event: WebSocketEvent, agentId: String, generation: Int) {
        guard let channel = channels[agentId], channel.generation == generation else { return }
        switch event {
        case .connected:
            channel.restartDelay = Self.initialRestartDelay
            update(agentId) { $0.connected = true }
        case .disconnected, .error:
            update(agentId) {
                $0.connected = false
                $0.synced = false
            }
        case .message(let text):
            apply(text, agentId: agentId)
        case .binary:
            break
        case .tokenRejected:
            // This token names one other agent, so the rejection is never the
            // user session's business: the next socket mints a fresh token.
            tokens[agentId] = nil
            scheduleRestart(agentId, generation: generation)
        case .accountRemoved, .incompatibleServer:
            // Final for that agent only. Its rows wait as "Connecting…"; the
            // next hold after the panel closes tries again.
            channels[agentId] = nil
            teardown(channel)
        }
    }

    /// The panel needs the session list and the workspaces; every other event
    /// of the channel concerns screens that only the connected agent has.
    private func apply(_ text: String, agentId: String) {
        switch AgentEnvelopeDemux.demux(text) {
        case .sessionsChanged(let list):
            update(agentId) {
                $0.sessions = list
                $0.synced = true
            }
        case .sessionUpdated(let session):
            update(agentId) { state in
                if let index = state.sessions.firstIndex(where: { $0.session_id == session.session_id }) {
                    state.sessions[index] = session
                } else {
                    state.sessions.append(session)
                }
            }
        case .workspacesChanged(let list):
            update(agentId) {
                $0.workspaces = list
                $0.workspaceSnapshots += 1
            }
        default:
            break
        }
    }

    private func update(_ agentId: String, _ change: (inout OtherAgentState) -> Void) {
        var state = states[agentId] ?? OtherAgentState()
        change(&state)
        if states[agentId] != state {
            states[agentId] = state
        }
    }

    private func scheduleRestart(_ agentId: String, generation: Int) {
        guard let channel = channels[agentId], channel.generation == generation, channel.restartTask == nil else {
            return
        }
        let delay = channel.restartDelay
        channel.restartTask = Task { [weak self, sleeper] in
            do {
                try await sleeper.sleep(for: delay)
            } catch {
                return
            }
            self?.restart(agentId, generation: generation, after: delay)
        }
    }

    private func restart(_ agentId: String, generation: Int, after delay: Duration) {
        guard let channel = channels[agentId], channel.generation == generation else { return }
        channels[agentId] = nil
        teardown(channel)
        open(agentId, restartDelay: min(delay * 2, Self.maxRestartDelay))
    }

    // MARK: - Tokens

    /// `fresh`: minted by this call, so a refusal of it is final.
    fileprivate func token(for agentId: String) async throws -> (value: String, fresh: Bool) {
        if let cached = tokens[agentId], cached.renewAt.map({ now() < $0 }) ?? true {
            return (cached.value, false)
        }
        return (try await mint(agentId), true)
    }

    /// After a 401: the cached token is dropped and one more is minted.
    fileprivate func renewToken(_ agentId: String) async -> String? {
        tokens[agentId] = nil
        return try? await mint(agentId)
    }

    private func mint(_ agentId: String) async throws -> String {
        if let pending = mints[agentId] {
            return try await pending.value
        }
        let epoch = accountEpoch
        let mintToken = self.mintToken
        let task = Task { try await mintToken(agentId) }
        mints[agentId] = task
        let result = await task.result
        if mints[agentId] == task {
            mints[agentId] = nil
        }
        let value = try result.get()
        guard epoch == accountEpoch else { throw CancellationError() }
        tokens[agentId] = CachedToken(value: value, renewAt: Self.renewDate(of: value))
        return value
    }

    private static func renewDate(of token: String) -> Date? {
        // A token whose `exp` cannot be read is kept, like one without it:
        // the relay's refusal is what drops it.
        guard let exp = try? JWT.expirationSeconds(of: token) else { return nil }
        return Date(timeIntervalSince1970: TimeInterval(exp) - tokenRenewMargin)
    }
}

/// The per-agent token cache as an `AgentAPI` token provider: a 401 drops
/// the cached token, and the one retry gets a fresh one.
private struct ChannelTokens: AgentTokenProviding {
    let channels: OtherAgentChannels
    let agentId: String

    func validToken() async -> AgentToken? {
        guard let token = try? await channels.token(for: agentId) else { return nil }
        return AgentToken(value: token.value, justRefreshed: token.fresh)
    }

    func refreshedToken() async -> String? {
        await channels.renewToken(agentId)
    }
}
