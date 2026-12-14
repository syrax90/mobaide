import Foundation

/// App-scoped live custom-agent-type list (Android `CustomAgentTypesRepository`).
///
/// Two lists, and `types()` streams the one that applies to the connected
/// computer (PROTOCOL.md, "Custom agent types on the agent"):
///
/// - The account list of the relay, mutated by REST responses and by
///   `custom_type.*` pushes that `UserEventBus` routes here through
///   `CustomTypeSyncApplying`. Upserts key on `id` only (idempotent; the
///   server is the single writer). It serves agents without the capability.
/// - The own list of a connected agent with
///   `capabilities.custom_agent_types.local`, from its API and its
///   `custom_agent_types.changed` events. The relay adds no launch command
///   for such an agent. Leaving the connected state forgets it.
///
/// It also holds the account's order of the mode picker's cards (built-in
/// modes and custom types, by mode id), from `GET /api/session-mode-order` and
/// the `session_mode_order.updated` push. `modeOrder()` streams the order to
/// show: a save in flight shows its own order until the server confirms it.
@MainActor
final class CustomAgentTypesRepository: CustomTypeSyncApplying {
    /// The own list of one agent. `types` is nil until the first answer.
    private struct AgentList {
        let agentId: String
        var types: [CustomAgentTypeDto]?
    }

    private let centralAPI: CentralAPI
    private let userIdentityStore: UserIdentityStore
    private let agentAPI: AgentAPI?
    private let connectedAgentId: @MainActor () -> String?
    private let broadcaster = Broadcaster<[CustomAgentTypeDto]>.stateFlow()

    /// The list that applies to the connected computer.
    private(set) var currentTypes: [CustomAgentTypeDto] = []
    /// The account list of the relay, whatever computer is connected.
    private(set) var accountTypes: [CustomAgentTypeDto] = []
    private var agentList: AgentList?
    /// Counts the `custom_agent_types.changed` events. A REST answer read
    /// before an event is older than that event and is not applied.
    private var agentListEvents = 0
    private var subscriptions: [Task<Void, Never>] = []

    private let modeOrderBroadcaster = Broadcaster<[String]>.stateFlow()
    private var serverModeOrder = SessionModeOrderDto.empty
    private var pendingModeOrder: [String]?
    /// The last save in the chain; each new save waits for it, so saves reach
    /// the server in the order the user made them.
    private var modeOrderSaveTail: Task<Void, Never>?
    private(set) var currentModeOrder: [String] = []

    init(
        centralAPI: CentralAPI,
        userIdentityStore: UserIdentityStore,
        agentAPI: AgentAPI? = nil,
        connectedAgentId: @escaping @MainActor () -> String? = { nil }
    ) {
        self.centralAPI = centralAPI
        self.userIdentityStore = userIdentityStore
        self.agentAPI = agentAPI
        self.connectedAgentId = connectedAgentId
        broadcaster.emit([])
        modeOrderBroadcaster.emit([])
    }

    /// Idempotent. Subscribe before `AgentEventBus.start()` so the list in the
    /// snapshot of the first events connection is not missed.
    func start(agentEvents: AsyncStream<AgentEvent>, authStates: AsyncStream<AuthState>) {
        guard subscriptions.isEmpty else { return }
        subscriptions.append(Task { [weak self] in
            for await event in agentEvents {
                if case .customAgentTypesChanged(let list) = event {
                    self?.applyAgentEvent(list)
                }
            }
        })
        subscriptions.append(Task { [weak self] in
            for await state in authStates where state != .fullyConnected {
                self?.forgetAgentList()
            }
        })
    }

    func types() -> AsyncStream<[CustomAgentTypeDto]> {
        broadcaster.subscribe()
    }

    /// The connected computer keeps its own list (capability
    /// `custom_agent_types.local`): types are read, saved and started there.
    var isAgentLocal: Bool {
        guard let agentList, let agentId = connectedAgentId() else { return false }
        return agentList.agentId == agentId
    }

    private func publish() {
        let list = isAgentLocal ? (agentList?.types ?? []) : accountTypes
        currentTypes = list
        broadcaster.emit(list)
    }

    private func setAccountTypes(_ list: [CustomAgentTypeDto]) {
        accountTypes = list
        publish()
    }

    // MARK: - CustomTypeSyncApplying

    func refreshCustomTypes() async throws {
        // Account-generation guard: a refresh started for one account must not
        // apply after logout cleared the cache (or after another account
        // signed in) — the stale response would silently repopulate it. The
        // user id is the generation marker (unlike the token, it survives
        // token refresh mid-flight).
        let requestUserId = userIdentityStore.getUserId()
        let list = try await centralAPI.listCustomAgentTypes(userToken: try userToken())
        guard userIdentityStore.getUserId() == requestUserId else { return }
        setAccountTypes(list)
    }

    func applyUpserted(_ type: CustomAgentTypeDto) async {
        setAccountTypes(Self.upserting(type, into: accountTypes))
    }

    func applyDeleted(typeId: String) async {
        setAccountTypes(accountTypes.filter { $0.id != typeId })
    }

    func clear() async {
        accountTypes = []
        agentList = nil
        publish()
        serverModeOrder = .empty
        pendingModeOrder = nil
        publishModeOrder()
    }

    private static func upserting(_ type: CustomAgentTypeDto, into list: [CustomAgentTypeDto]) -> [CustomAgentTypeDto] {
        var list = list
        if let index = list.firstIndex(where: { $0.id == type.id }) {
            list[index] = type
        } else {
            list.append(type)
        }
        return list
    }

    // MARK: - The list of the connected agent

    /// The answer of `GET /api/version` of the connected agent. For an agent
    /// with the capability, its own list is read when it is not known yet.
    func applyAgentCapability(_ version: VersionInfoResponse) async {
        guard let agentId = connectedAgentId() else { return }
        guard version.customAgentTypesLocal else {
            if agentList?.agentId == agentId {
                agentList = nil
                publish()
            }
            return
        }
        if agentList?.agentId != agentId {
            agentList = AgentList(agentId: agentId)
            publish()
        }
        guard agentList?.types == nil else { return }
        try? await refreshAgentTypes()
    }

    /// Reads the list of the connected agent again, when it keeps its own.
    /// An event that arrived in the meantime is newer and wins.
    func refreshAgentTypes() async throws {
        guard let agentAPI, isAgentLocal, let agentId = connectedAgentId() else { return }
        let before = agentListEvents
        let list = try await agentAPI.listCustomAgentTypes()
        guard isCurrent(agentId: agentId, events: before) else { return }
        applyAgentList(list)
    }

    private func isCurrent(agentId: String, events: Int) -> Bool {
        agentListEvents == events && connectedAgentId() == agentId && agentList?.agentId == agentId
    }

    private func applyAgentEvent(_ list: CustomAgentTypesResponse) {
        agentListEvents += 1
        applyAgentList(list)
    }

    private func applyAgentList(_ list: CustomAgentTypesResponse) {
        guard let agentId = connectedAgentId() else { return }
        agentList = AgentList(agentId: agentId, types: list.types)
        publish()
    }

    private func forgetAgentList() {
        guard agentList != nil else { return }
        agentList = nil
        publish()
    }

    // MARK: - Mode-picker order

    func modeOrder() -> AsyncStream<[String]> {
        modeOrderBroadcaster.subscribe()
    }

    func refreshModeOrder() async throws {
        let requestUserId = userIdentityStore.getUserId()
        let order = try await centralAPI.getSessionModeOrder(userToken: try userToken())
        guard userIdentityStore.getUserId() == requestUserId else { return }
        await applyModeOrder(order)
    }

    /// Apply a server snapshot; one older than the cached version is dropped.
    func applyModeOrder(_ order: SessionModeOrderDto) async {
        guard order.version >= serverModeOrder.version else { return }
        serverModeOrder = order
        if pendingModeOrder == order.order { pendingModeOrder = nil }
        publishModeOrder()
    }

    /// Save `order` and show it at once. The save runs in its own task, so it
    /// finishes even if the wizard closes first. On failure the order falls
    /// back to the last one the server confirmed, and the error is rethrown.
    func saveModeOrder(_ order: [String]) async throws {
        let requestUserId = userIdentityStore.getUserId()
        pendingModeOrder = order
        publishModeOrder()
        let previous = modeOrderSaveTail
        let save = Task { @MainActor () -> Error? in
            await previous?.value
            defer { self.releasePendingModeOrder(order) }
            // A save queued before a sign-out must not run with the next
            // account's token and write this account's order into it.
            guard self.userIdentityStore.getUserId() == requestUserId else { return nil }
            do {
                let saved = try await self.centralAPI.putSessionModeOrder(
                    userToken: try self.userToken(),
                    order: order
                )
                if self.userIdentityStore.getUserId() == requestUserId {
                    await self.applyModeOrder(saved)
                }
                return nil
            } catch {
                return error
            }
        }
        modeOrderSaveTail = Task { _ = await save.value }
        if let error = await save.value { throw error }
    }

    private func releasePendingModeOrder(_ order: [String]) {
        guard pendingModeOrder == order else { return }
        pendingModeOrder = nil
        publishModeOrder()
    }

    private func publishModeOrder() {
        let order = pendingModeOrder ?? serverModeOrder.order
        guard order != currentModeOrder else { return }
        currentModeOrder = order
        modeOrderBroadcaster.emit(order)
    }

    // MARK: - Mutations

    // Mutations carry the same account-generation guard as
    // `refreshCustomTypes`: their Tasks outlive the screen, so a response
    // landing after an account switch must not write the previous account's
    // row into the cache the new account observes. The server row is still
    // returned on mismatch — only the cache write is skipped. A computer
    // with its own list gets the mutation instead of the relay, with the same
    // guard on the connected agent.

    @discardableResult
    func createType(name: String, command: String) async throws -> CustomAgentTypeDto {
        if let agentAPI, isAgentLocal, let agentId = connectedAgentId() {
            let before = agentListEvents
            let created = try await agentAPI.createCustomAgentType(CreateCustomAgentTypeRequest(name: name, command: command))
            applyAgentUpserted(created, agentId: agentId, events: before)
            return created
        }
        let requestUserId = userIdentityStore.getUserId()
        let created = try await centralAPI.createCustomAgentType(
            userToken: try userToken(),
            name: name,
            command: command
        )
        if userIdentityStore.getUserId() == requestUserId {
            await applyUpserted(created)
        }
        return created
    }

    @discardableResult
    func updateType(typeId: String, name: String, command: String) async throws -> CustomAgentTypeDto {
        let update = UpdateCustomAgentTypeRequest(name: name, command: command)
        if let agentAPI, isAgentLocal, let agentId = connectedAgentId() {
            let before = agentListEvents
            let updated = try await agentAPI.updateCustomAgentType(typeId: typeId, update: update)
            applyAgentUpserted(updated, agentId: agentId, events: before)
            return updated
        }
        let requestUserId = userIdentityStore.getUserId()
        let updated = try await centralAPI.updateCustomAgentType(
            userToken: try userToken(),
            typeId: typeId,
            update: update
        )
        if userIdentityStore.getUserId() == requestUserId {
            await applyUpserted(updated)
        }
        return updated
    }

    /// On a computer with its own list, the saved shortcuts of the kind stay:
    /// another computer can have a type with the same ID.
    func deleteType(typeId: String) async throws {
        if let agentAPI, isAgentLocal, let agentId = connectedAgentId() {
            let before = agentListEvents
            try await agentAPI.deleteCustomAgentType(typeId: typeId)
            guard isCurrent(agentId: agentId, events: before), var list = agentList else { return }
            list.types = list.types?.filter { $0.id != typeId }
            agentList = list
            publish()
            return
        }
        let requestUserId = userIdentityStore.getUserId()
        try await centralAPI.deleteCustomAgentType(userToken: try userToken(), typeId: typeId)
        guard userIdentityStore.getUserId() == requestUserId else { return }
        await applyDeleted(typeId: typeId)
    }

    /// An event that arrived during the request is a newer whole list: the
    /// agent sends one after each change, this one too, so it wins.
    private func applyAgentUpserted(_ type: CustomAgentTypeDto, agentId: String, events: Int) {
        guard isCurrent(agentId: agentId, events: events), var list = agentList else { return }
        list.types = Self.upserting(type, into: list.types ?? [])
        agentList = list
        publish()
    }

    private func userToken() throws -> String {
        guard let token = userIdentityStore.getUserAccessToken() else {
            throw APIError(code: -1, errorBody: "Not signed in")
        }
        return token
    }
}
