import Foundation

/// App-scoped live agent list (Android `AgentRepository`). The observable
/// cache is the merge of REST refreshes and `agent.status_changed` pushes that
/// `UserEventBus` routes here through `AgentStatusApplying`; whichever source
/// flips an agent online first is what the pairing watcher observes. Mutations
/// call the central server; create/delete/claim reconcile with a full refresh.
@MainActor
final class AgentRepository: AgentStatusApplying {
    private let centralAPI: CentralAPI
    private let userIdentityStore: UserIdentityStore
    private let broadcaster = Broadcaster<[AgentSummaryResponse]>.stateFlow()
    private let listReadBroadcaster = Broadcaster<Bool>.stateFlow()

    private(set) var currentAgents: [AgentSummaryResponse] = []
    /// Bumped on each order save: a save that a later drop replaced neither
    /// sends nor lands.
    private var orderGeneration = 0
    private var orderSave: Task<Void, Never>?
    /// Order saves started and not yet settled (see `applyAgentOrder`).
    private var orderSavesInFlight = 0
    /// The order the server last confirmed, which a failed save falls back to
    /// when it cannot reload the list (offline).
    private var savedOrder: [String] = []

    init(centralAPI: CentralAPI, userIdentityStore: UserIdentityStore) {
        self.centralAPI = centralAPI
        self.userIdentityStore = userIdentityStore
        broadcaster.emit([])
        listReadBroadcaster.emit(false)
    }

    func agents() -> AsyncStream<[AgentSummaryResponse]> {
        broadcaster.subscribe()
    }

    /// True once `GET /api/agents` of the signed-in account answered, also
    /// with an error or with no agents; false again after `clear()`. Unlike
    /// the empty first value of `agents()`, it tells "not read" from "no agents".
    func listReads() -> AsyncStream<Bool> {
        listReadBroadcaster.subscribe()
    }

    private func setAgents(_ list: [AgentSummaryResponse]) {
        currentAgents = list
        broadcaster.emit(list)
    }

    // MARK: - AgentStatusApplying

    func refreshAgents() async throws {
        // Account-generation guard (`ShortcutsRepository.refreshShortcuts`):
        // a response for the previous account must not repopulate the cache
        // after sign-out or an account switch cleared it.
        let requestUserId = userIdentityStore.getUserId()
        let list: [AgentSummaryResponse]
        do {
            list = try await centralAPI.listAgents(userToken: try userToken())
        } catch {
            if requestUserId != nil, userIdentityStore.getUserId() == requestUserId, !Task.isCancelled {
                listReadBroadcaster.emit(true)
            }
            throw error
        }
        guard userIdentityStore.getUserId() == requestUserId else { return }
        // An agent whose ID is not valid is not shown: nothing may pin it,
        // connect to it or call it.
        let agents = list.filter { WireID.isValidAgentId($0.agent_id) }
        setAgents(agents)
        savedOrder = agents.map(\.agent_id)
        listReadBroadcaster.emit(true)
    }

    func clear() async {
        setAgents([])
        listReadBroadcaster.emit(false)
    }

    /// `agent_order.updated` from the server. Skipped while this device saves an
    /// order: the echo of an earlier drop would undo a later one for a round
    /// trip, and the save in flight writes last on the server anyway.
    func applyAgentOrder(_ agentIds: [String]) async {
        guard orderSavesInFlight == 0 else { return }
        savedOrder = agentIds
        sortAgents(by: agentIds)
    }

    /// Puts the cached list in the order of `agentIds`. An agent the order does
    /// not name goes last; the sort is stable.
    private func sortAgents(by agentIds: [String]) {
        let rank = Dictionary(agentIds.enumerated().map { ($1, $0) }, uniquingKeysWith: { first, _ in first })
        let sorted = currentAgents.enumerated().sorted { lhs, rhs in
            let left = rank[lhs.element.agent_id] ?? Int.max
            let right = rank[rhs.element.agent_id] ?? Int.max
            return left != right ? left < right : lhs.offset < rhs.offset
        }.map(\.element)
        guard sorted != currentAgents else { return }
        setAgents(sorted)
    }

    /// Cached agent for `id`, or nil when the account does not own one by that
    /// id. Callers that act on an id from outside the app must resolve it here
    /// first — the list is `GET /api/agents` under the user's own token.
    func agent(id: String) -> AgentSummaryResponse? {
        currentAgents.first { $0.agent_id == id }
    }

    /// Resolve `id`, refreshing once when it is not cached. Returning nil means
    /// the account genuinely does not own it; a refresh failure *throws* rather
    /// than reporting nil, so a caller cannot mistake "we could not find out"
    /// for "no such agent" — the cache is empty on every cold start, so that
    /// distinction carries the whole first lookup after launch.
    func resolveAgent(id: String) async throws -> AgentSummaryResponse? {
        if let cached = agent(id: id) { return cached }
        try await refreshAgents()
        return agent(id: id)
    }

    /// Resolve `id` from a fresh list, for a caller about to drop the current
    /// connection on the answer: the cache keeps an agent removed on another
    /// device until the next refresh.
    func resolveFreshAgent(id: String) async throws -> AgentSummaryResponse? {
        try await refreshAgents()
        return agent(id: id)
    }

    /// Patch one agent's `online` flag in place, and its protocol version and
    /// strict mode hint when the event carries them. No-op when the agent is
    /// not cached or nothing changed, which avoids spurious emits.
    func updateAgentOnline(agentId: String, online: Bool, protocolVersion: Int?, strictMode: Bool? = nil) async {
        guard let index = currentAgents.firstIndex(where: { $0.agent_id == agentId }) else { return }
        let existing = currentAgents[index]
        let version = protocolVersion ?? existing.agent_protocol_version
        let strict = strictMode ?? existing.strict_mode
        guard existing.online != online || existing.agent_protocol_version != version || existing.strict_mode != strict
        else { return }
        var list = currentAgents
        list[index] = existing.with(online: online, agentProtocolVersion: version, strictMode: strict)
        setAgents(list)
    }

    // MARK: - Mutations

    /// Saves the account's order of its agents, first to last, one save at a
    /// time in drop order. The cached list takes the new order at once, and the
    /// server's answer when it comes. A failed save reloads the list and
    /// throws, unless a later drop replaced it.
    func reorderAgents(_ agentIds: [String]) async throws {
        orderGeneration += 1
        let generation = orderGeneration
        sortAgents(by: agentIds)
        orderSavesInFlight += 1
        defer { orderSavesInFlight -= 1 }
        let previous = orderSave
        let requestUserId = userIdentityStore.getUserId()
        let save = Task<Result<[AgentSummaryResponse]?, any Error>, Never> { [centralAPI] in
            await previous?.value
            // Replaced by a later drop, or queued under an account that has since signed out.
            guard generation == self.orderGeneration,
                  self.userIdentityStore.getUserId() == requestUserId else { return .success(nil) }
            do {
                let token = try self.userToken()
                return .success(try await centralAPI.putAgentOrder(userToken: token, agentIds: agentIds))
            } catch {
                return .failure(error)
            }
        }
        orderSave = Task { _ = await save.value }
        switch await save.value {
        case .success(let list):
            guard let list, generation == orderGeneration,
                  userIdentityStore.getUserId() == requestUserId else { return }
            let agents = list.filter { WireID.isValidAgentId($0.agent_id) }
            setAgents(agents)
            savedOrder = agents.map(\.agent_id)
        case .failure(let error):
            guard generation == orderGeneration else { return }
            do {
                try await refreshAgents()
            } catch {
                sortAgents(by: savedOrder)
            }
            throw error
        }
    }

    @discardableResult
    func createAgent(name: String) async throws -> CreateAgentResponse {
        let response = try await centralAPI.createAgent(userToken: try userToken(), name: name)
        // Best-effort: a failed list refresh must never discard the one-time
        // token in `response` (the bus/next refresh reconciles the list).
        try? await refreshAgents()
        return response
    }

    /// Rotates the agent's credentials only; the list row is unchanged, so no
    /// refresh (Android parity).
    @discardableResult
    func reregisterAgent(agentId: String) async throws -> ReRegisterAgentResponse {
        try await centralAPI.reregisterAgent(userToken: try userToken(), agentId: agentId)
    }

    /// With `uninstall`, the agent also deletes itself from its host — at once
    /// when online, otherwise on its next connect within 30 days.
    func deleteAgent(agentId: String, uninstall: Bool = false) async throws {
        try await centralAPI.deleteAgent(userToken: try userToken(), agentId: agentId, uninstall: uninstall)
        // Remove the row locally first: a failed best-effort refresh must not
        // leave a stale, tappable row that would connect to a deleted agent
        // (there is no agent.deleted user event to self-heal the list).
        setAgents(currentAgents.filter { $0.agent_id != agentId })
        try? await refreshAgents()
    }

    @discardableResult
    func claimAgentByPairing(request: PairingClaimRequest) async throws -> PairingClaimResponse {
        let response = try await centralAPI.claimAgentByPairing(userToken: try userToken(), request: request)
        try Self.checkAgentId(response.agent_id)
        // Best-effort: the claim already succeeded server-side and the pairing
        // watcher refreshes again, so a failed refresh must not fail the claim.
        try? await refreshAgents()
        return response
    }

    /// Mint a short pairing code to retype on the machine being paired.
    ///
    /// The reverse of `claimAgentByPairing`: nothing has to be copied *off* the
    /// agent host, which is what makes it work where a camera cannot reach.
    func mintDeviceCode() async throws -> DeviceCodeMintResponse {
        try await centralAPI.mintDeviceCode(userToken: try userToken())
    }

    func deviceCodeStatus(requestId: String) async throws -> DeviceCodeStatusResponse {
        try await centralAPI.getDeviceCodeStatus(userToken: try userToken(), requestId: requestId)
    }

    /// Approve a redeemed code; refreshes the agent list like a QR claim does.
    @discardableResult
    func confirmDeviceCode(
        requestId: String,
        request: DeviceCodeConfirmRequest
    ) async throws -> PairingClaimResponse {
        let response = try await centralAPI.confirmDeviceCode(
            userToken: try userToken(),
            requestId: requestId,
            request: request
        )
        try Self.checkAgentId(response.agent_id)
        // Best-effort for the same reason as the QR claim: the pairing already
        // succeeded server-side and the watcher refreshes again.
        try? await refreshAgents()
        return response
    }

    func cancelDeviceCode(requestId: String) async throws {
        try await centralAPI.cancelDeviceCode(userToken: try userToken(), requestId: requestId)
    }

    func trustPin() async throws -> TrustPinResponse {
        try await centralAPI.getTrustPin(userToken: try userToken())
    }

    private static func checkAgentId(_ agentId: String) throws {
        guard WireID.isValidAgentId(agentId) else {
            throw APIError(code: -1, errorBody: "The server sent an agent ID that is not valid")
        }
    }

    private func userToken() throws -> String {
        guard let token = userIdentityStore.getUserAccessToken() else {
            throw APIError(code: -1, errorBody: "Not signed in")
        }
        return token
    }
}
