import Foundation

/// The device management paths of PROTOCOL.md, "Secure channel device
/// management": reads and orders that exist only on the request channel of an
/// agent whose key the signed-in account has pinned. Nothing here ever goes to
/// the proxy route: an agent with no pin gets no order.
///
/// It works for any computer of the account, not only the connected one: the
/// token of a connection to another computer is minted for that computer and
/// kept in memory only.
///
/// Orders that must reach their agent (an add order of an approval, a remove
/// order after an account device removal) go through the order queue: the
/// entry is stored first, then the entries of the agent are sent in order,
/// each with its stored request ID. A connection that opens to an agent, and
/// an agent that the list shows online, send its entries again
/// (PROTOCOL.md, "Secure channel order queue").
///
/// An approval ticket that this device holds for an agent waits in the same
/// way: the `requests` connection opens for it when the list shows the agent
/// online, and its open request carries the ticket.
actor SecureDeviceOrders {
    static let devicesPath = "/api/secure/devices"
    static let removePath = "/api/secure/devices/remove"
    static let settingsPath = "/api/secure/settings"
    static let uninstallPath = "/api/secure/uninstall"
    /// A minted token is used until this long before it expires.
    private static let tokenLeeway: TimeInterval = 60
    private static let unknownExpiryLifetime: TimeInterval = 5 * 60

    enum CallError: Error, Equatable {
        /// The signed-in account has no pinned key for this agent, or the keys
        /// cannot be read. Nothing was sent.
        case notSecured
        case signedOut
    }

    /// What became of one order.
    enum OrderOutcome: Equatable, Sendable {
        /// The agent answered. The entry left the queue.
        case answered(AgentChannelResponse)
        /// The order waits in the queue for the agent.
        case queued
        /// Neither sent nor stored: no pin, or a store that cannot be read.
        case notSent
        /// Neither sent nor stored: the queue holds 200 entries already.
        case queueFull
        /// Neither sent nor stored: the agent list says that this computer
        /// takes no device orders. The user updates Mobaide on it.
        case agentOutdated
    }

    private let keyring: SecureChannelKeyring
    private let requests: SecureRequestRouter
    private let queue: SecureOrderQueue
    private let tokenStore: TokenStore
    private let agentTokens: any AgentTokenProviding
    private let userToken: @Sendable () -> String?
    private let mintToken: @Sendable (_ userToken: String, _ agentId: String) async throws -> String
    private let relayServerURL: @Sendable () -> String
    private let now: @Sendable () -> Date

    private var mintedTokens: [String: (token: String, until: Date)] = [:]
    /// The last flush of each agent. Each new flush waits for it, so the
    /// entries of one agent go out one pass at a time and in order.
    private var flushTails: [String: Task<[String: AgentChannelResponse], Never>] = [:]
    /// Agents with a flush that a new connection asked for and that has not started.
    private var flushAfterOpenPending: Set<String> = []
    /// When the last flush of each agent ended.
    private var lastFlushEnded: [String: Date] = [:]
    /// The number of the newest pass of each agent: only that pass clears its tail.
    private var flushGenerations: [String: Int] = [:]
    /// The last agent list, for the retry while an agent stays online.
    private var lastAgents: [AgentSummaryResponse] = []
    private var retryTask: Task<Void, Never>?

    init(
        keyring: SecureChannelKeyring,
        requests: SecureRequestRouter,
        queue: SecureOrderQueue,
        tokenStore: TokenStore,
        agentTokens: any AgentTokenProviding,
        userToken: @escaping @Sendable () -> String?,
        mintToken: @escaping @Sendable (_ userToken: String, _ agentId: String) async throws -> String,
        relayServerURL: @escaping @Sendable () -> String,
        now: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.keyring = keyring
        self.requests = requests
        self.queue = queue
        self.tokenStore = tokenStore
        self.agentTokens = agentTokens
        self.userToken = userToken
        self.mintToken = mintToken
        self.relayServerURL = relayServerURL
        self.now = now
    }

    // MARK: - Reads and direct orders

    func deviceList(agentId: String) async throws -> SecureDeviceListResponse {
        let response = try checked(await call(agentId: agentId, method: "GET", path: Self.devicesPath))
        return try WireJSON.decoder().decode(SecureDeviceListResponse.self, from: response.body)
    }

    /// The agent's answer: its setting after the change.
    func setRefuseBrowsers(agentId: String, _ refuse: Bool) async throws -> Bool {
        let answer = try await putSettings(agentId: agentId, SecureSettingsBody(refuse_browsers: refuse))
        guard let refuseBrowsers = answer.refuse_browsers else { throw Self.settingMissing }
        return refuseBrowsers
    }

    /// Turns strict mode on (PROTOCOL.md, "Secure channel strict mode"); no
    /// order turns it off. Only for an agent whose device list has the key
    /// `strict_mode`. `refuseBrowsers` also refuses browsers in the same
    /// order. The agent's answer: its settings after the change.
    func turnStrictModeOn(
        agentId: String, refuseBrowsers: Bool = false
    ) async throws -> (strictMode: Bool, refuseBrowsers: Bool?) {
        let body = SecureSettingsBody(refuse_browsers: refuseBrowsers ? true : nil, strict_mode: true)
        let answer = try await putSettings(agentId: agentId, body)
        guard let strictMode = answer.strict_mode, !refuseBrowsers || answer.refuse_browsers != nil else {
            throw Self.settingMissing
        }
        return (strictMode, answer.refuse_browsers)
    }

    /// Orders the computer to uninstall Mobaide from itself. Not queued. An
    /// answer other than `2xx` throws: the computer uninstalls nothing.
    func uninstall(agentId: String) async throws {
        _ = try checked(await call(agentId: agentId, method: "POST", path: Self.uninstallPath))
    }

    private static let settingMissing = APIError(code: -1, errorBody: "The computer did not confirm the setting.")

    private func putSettings(agentId: String, _ settings: SecureSettingsBody) async throws -> SecureSettingsBody {
        let body = try Self.encode(settings)
        let response = try checked(await call(agentId: agentId, method: "PUT", path: Self.settingsPath, body: body))
        return try WireJSON.decoder().decode(SecureSettingsBody.self, from: response.body)
    }

    // MARK: - Queued orders

    /// Stores the order, then sends the agent's entries in order when it is
    /// online. An offline agent gets it from the queue later. `deviceName`
    /// stays in the entry on this device, for the list of waiting orders.
    func order(
        agentId: String,
        path: String,
        body: Data,
        online: Bool,
        supportsDeviceOrders: Bool? = nil,
        deviceName: String? = nil
    ) async -> OrderOutcome {
        await placeOrder(
            agentId: agentId,
            path: path,
            body: body,
            online: online,
            supportsDeviceOrders: supportsDeviceOrders,
            deviceName: deviceName
        ).outcome
    }

    /// `order`, with the request ID of the entry that it stored: a caller
    /// can take a `queued` order back with `withdraw`.
    ///
    /// `supportsDeviceOrders` is `supports_device_orders` of the agent's
    /// entry in the agent list, or nil when the list has no entry for it.
    /// False: no order goes out and none is queued (PROTOCOL.md, "Secure
    /// channel device management", Capability).
    func placeOrder(
        agentId: String,
        path: String,
        body: Data,
        online: Bool,
        supportsDeviceOrders: Bool? = nil,
        deviceName: String? = nil
    ) async -> (requestId: String?, outcome: OrderOutcome) {
        if supportsDeviceOrders == false { return (nil, .agentOutdated) }
        guard let userId = keyring.userId, case .channel = requests.route(agentId: agentId) else {
            return (nil, .notSent)
        }
        let entry = SecureQueuedOrder(
            agent_id: agentId,
            path: path,
            body: body,
            request_id: requests.newRequestId(),
            created_at: now(),
            device_name: deviceName
        )
        do {
            try queue.append(entry, userId: userId)
        } catch is SecureOrderQueue.Full {
            return (nil, .queueFull)
        } catch {
            return (nil, .notSent)
        }
        guard online else { return (entry.request_id, .queued) }
        if let answer = await flush(agentId: agentId)[entry.request_id] {
            return (entry.request_id, .answered(answer))
        }
        // An online computer kept the order (no answer, or an answer that
        // keeps it): try again later, also when the agent list stays the same.
        scheduleRetry(after: Self.retryAfter)
        return (entry.request_id, .queued)
    }

    /// Takes a queued order back out of the queue of the signed-in account.
    func withdraw(requestId: String) {
        guard let userId = keyring.userId else { return }
        try? queue.remove(requestId: requestId, userId: userId)
    }

    /// What became of the order to one agent.
    struct AgentOrderResult: Equatable, Sendable {
        let agentId: String
        let outcome: OrderOutcome
    }

    /// A remove order for a relay device ID to each agent that the signed-in
    /// account has pinned. `agents` is the account's list; when it is empty,
    /// every pinned agent gets the order through the queue. Each agent gets
    /// one order, also when the list names it twice.
    func removeEverywhere(
        deviceId: String,
        deviceName: String? = nil,
        agents: [AgentSummaryResponse],
        orderedAt: Date
    ) async -> [AgentOrderResult] {
        guard DeviceLink.isDeviceId(deviceId),
              let body = try? Self.removeOrderBody(deviceId: deviceId, orderedAt: orderedAt),
              let pins = try? keyring.pinnedAgentKeys()
        else { return [] }
        let online = Dictionary(agents.map { ($0.agent_id, $0.online) }, uniquingKeysWith: { $0 || $1 })
        let supports = Dictionary(
            agents.map { ($0.agent_id, $0.supports_device_orders) }, uniquingKeysWith: { $0 || $1 }
        )
        let targets = agents.isEmpty ? Array(pins.keys) : pins.keys.filter { online[$0] != nil }
        return await withTaskGroup(of: AgentOrderResult.self) { group in
            for agentId in targets {
                group.addTask {
                    let outcome = await self.order(
                        agentId: agentId,
                        path: Self.removePath,
                        body: body,
                        online: online[agentId] ?? false,
                        supportsDeviceOrders: supports[agentId],
                        deviceName: deviceName
                    )
                    return AgentOrderResult(agentId: agentId, outcome: outcome)
                }
            }
            var results: [AgentOrderResult] = []
            for await result in group {
                results.append(result)
            }
            return results
        }
    }

    /// The agent list can show an agent online for a long time, and an order
    /// can get no answer from it: one more try this long after the last one.
    static let retryAfter: TimeInterval = 30

    /// The agents of the list that are online and have entries, or for which this device holds an
    /// approval ticket: their `requests` connection opens now. An agent whose flush runs, or ended
    /// less than `retryAfter` ago, waits; while it stays online, this runs again without a new list.
    func flushOnline(_ agents: [AgentSummaryResponse]) {
        lastAgents = agents
        guard let userId = keyring.userId, var waiting = try? queue.agentsWithEntries(userId: userId) else { return }
        waiting.formUnion(((try? keyring.approvalTickets()) ?? [:]).keys)
        guard !waiting.isEmpty else { return }
        let current = now()
        var retryIn = TimeInterval.infinity
        for agent in agents where agent.online && waiting.contains(agent.agent_id) {
            let agentId = agent.agent_id
            let sinceLast = current.timeIntervalSince(lastFlushEnded[agentId] ?? .distantPast)
            if flushTails[agentId] != nil {
                retryIn = min(retryIn, Self.retryAfter)
            } else if sinceLast < Self.retryAfter {
                retryIn = min(retryIn, Self.retryAfter - sinceLast)
            } else {
                retryIn = min(retryIn, Self.retryAfter)
                _ = enqueueFlush(agentId: agentId, afterOpen: false)
            }
        }
        if retryIn.isFinite {
            scheduleRetry(after: max(retryIn, 1))
        }
    }

    /// This device stored an approval ticket: the agents that the last list
    /// shows online get theirs now.
    func presentTickets() {
        flushOnline(lastAgents)
    }

    private func scheduleRetry(after delay: TimeInterval) {
        guard retryTask == nil else { return }
        retryTask = Task {
            try? await Task.sleep(for: .seconds(delay))
            guard !Task.isCancelled else { return }
            self.retryTask = nil
            self.flushOnline(self.lastAgents)
        }
    }

    /// A `requests` connection opened to an agent: its entries go out on it.
    nonisolated func requestsConnectionOpened(agentId: String, token: String) {
        Task { await self.flushAfterOpen(agentId: agentId, token: token) }
    }

    private func flushAfterOpen(agentId: String, token: String) async {
        guard !flushAfterOpenPending.contains(agentId),
              let userId = keyring.userId,
              (try? queue.agentsWithEntries(userId: userId))?.contains(agentId) == true
        else { return }
        if tokenStore.getAgentId() != agentId, mintedTokens[agentId] == nil {
            remember(token, agentId: agentId)
        }
        flushAfterOpenPending.insert(agentId)
        _ = await enqueueFlush(agentId: agentId, afterOpen: true).value
    }

    /// Sends the stored entries of one agent, oldest first. The answers of
    /// this pass by request ID; an entry without one is still in the queue.
    func flush(agentId: String) async -> [String: AgentChannelResponse] {
        await enqueueFlush(agentId: agentId, afterOpen: false).value
    }

    private func enqueueFlush(agentId: String, afterOpen: Bool) -> Task<[String: AgentChannelResponse], Never> {
        let previous = flushTails[agentId]
        let generation = flushGenerations[agentId, default: 0] + 1
        flushGenerations[agentId] = generation
        // The body runs on this actor, after this method returns: `flushTails`
        // holds the task by then. The last pass clears it before it returns its
        // answers, so a caller that awaited it never sees a stale tail.
        let task = Task {
            _ = await previous?.value
            if afterOpen {
                self.flushAfterOpenPending.remove(agentId)
            }
            let answers = await self.sendEntries(agentId: agentId)
            self.lastFlushEnded[agentId] = self.now()
            if self.flushGenerations[agentId] == generation {
                self.flushTails[agentId] = nil
            }
            return answers
        }
        flushTails[agentId] = task
        return task
    }

    /// Stops at the first entry that stays: the entries after it wait too,
    /// so that the agent gets them in order.
    private func sendEntries(agentId: String) async -> [String: AgentChannelResponse] {
        guard let userId = keyring.userId,
              let entries = try? queue.entries(userId: userId, agentId: agentId)
        else { return [:] }
        if entries.isEmpty {
            await presentTicket(agentId: agentId)
        }
        var answers: [String: AgentChannelResponse] = [:]
        for entry in entries {
            guard keyring.userId == userId else { break }
            let response: AgentChannelResponse
            do {
                response = try await call(
                    agentId: agentId,
                    method: Self.method(of: entry.path),
                    path: entry.path,
                    body: entry.body,
                    requestId: entry.request_id
                )
            } catch {
                break
            }
            guard Self.answerEndsEntry(response.status) else { break }
            try? queue.remove(requestId: entry.request_id, userId: userId)
            answers[entry.request_id] = response
        }
        return answers
    }

    /// Opens the `requests` connection of an agent for the approval ticket
    /// alone. With entries, the first of them opens it. The open result
    /// decides what becomes of the ticket, so nothing is read here.
    private func presentTicket(agentId: String) async {
        guard keyring.heldApprovalTicket(agentId: agentId) != nil,
              case .channel = requests.route(agentId: agentId)
        else { return }
        let relay = relayServerURL()
        for renew in [false, true] {
            do {
                let token = try await accessToken(agentId: agentId, renew: renew)
                try await requests.connect(agentId: agentId, relayServerURL: relay, token: token)
                return
            } catch SecureRequestError.tokenRejected {
                continue
            } catch {
                return
            }
        }
    }

    /// An entry goes away after `2xx`, `400`, `403`, `404` or `409`. Every
    /// other answer keeps it, like no answer: the contract names `503`, `504`
    /// and other `5xx`, and a `429` or any other status is read the same way.
    static func answerEndsEntry(_ status: Int) -> Bool {
        (200...299).contains(status) || [400, 403, 404, 409].contains(status)
    }

    private static func method(of path: String) -> String {
        path == settingsPath ? "PUT" : "POST"
    }

    // MARK: - The request channel

    /// One call on the agent's request channel. A token that the relay
    /// refused is replaced once; the call did not run, so it keeps its ID.
    private func call(
        agentId: String,
        method: String,
        path: String,
        body: Data? = nil,
        requestId: String? = nil
    ) async throws -> AgentChannelResponse {
        guard keyring.userId != nil else { throw CallError.signedOut }
        guard case .channel = requests.route(agentId: agentId) else { throw CallError.notSecured }
        let request = AgentChannelRequest(
            requestId: requestId ?? requests.newRequestId(),
            method: method,
            path: path,
            body: body
        )
        let relay = relayServerURL()
        do {
            let token = try await accessToken(agentId: agentId, renew: false)
            return try await requests.send(request, agentId: agentId, relayServerURL: relay, token: token)
        } catch SecureRequestError.tokenRejected {
            let token = try await accessToken(agentId: agentId, renew: true)
            do {
                return try await requests.send(request, agentId: agentId, relayServerURL: relay, token: token)
            } catch SecureRequestError.tokenRejected {
                throw APIError(code: 401, errorBody: #"{"detail":"Session expired"}"#)
            }
        }
    }

    private func checked(_ response: AgentChannelResponse) throws -> AgentChannelResponse {
        guard (200...299).contains(response.status) else {
            throw APIError(code: response.status, errorBody: String(decoding: response.body, as: UTF8.self))
        }
        return response
    }

    /// The token of the connected computer, or one minted for this computer
    /// alone. A minted token stays in memory until it expires.
    private func accessToken(agentId: String, renew: Bool) async throws -> String {
        if tokenStore.getAgentId() == agentId {
            let token = renew ? await agentTokens.refreshedToken() : await agentTokens.validToken()?.value
            guard let token else { throw APIError(code: 401, errorBody: #"{"detail":"Session expired"}"#) }
            return token
        }
        if !renew, let cached = mintedTokens[agentId], cached.until > now() {
            return cached.token
        }
        mintedTokens[agentId] = nil
        guard let user = userToken() else { throw CallError.signedOut }
        let minted = try await mintToken(user, agentId)
        remember(minted, agentId: agentId)
        return minted
    }

    private func remember(_ token: String, agentId: String) {
        let until: Date
        if let exp = try? JWT.expirationSeconds(of: token) {
            until = Date(timeIntervalSince1970: TimeInterval(exp) - Self.tokenLeeway)
        } else {
            until = now().addingTimeInterval(Self.unknownExpiryLifetime)
        }
        mintedTokens[agentId] = (token, until)
    }

    /// Forgets the minted tokens and the retry, for example at sign-out.
    func forgetTokens() {
        mintedTokens = [:]
        retryTask?.cancel()
        retryTask = nil
        lastAgents = []
        lastFlushEnded = [:]
    }

    private static func encode<T: Encodable>(_ value: T) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        return try encoder.encode(value)
    }

    /// Integer Unix seconds of the device clock, for `ordered_at`.
    static func unixSeconds(_ date: Date) -> Int64 {
        Int64(date.timeIntervalSince1970.rounded(.down))
    }

    static func addOrderBody(for code: ApprovalCode, orderedAt: Date) throws -> Data {
        try encode(SecureDeviceAddOrder(
            device_key: code.deviceKey,
            name: code.name,
            platform: code.platform,
            device_id: code.deviceId,
            ordered_at: unixSeconds(orderedAt)
        ))
    }

    static func removeOrderBody(deviceKey: String, orderedAt: Date) throws -> Data {
        try encode(SecureDeviceRemoveOrder(device_key: deviceKey, device_id: nil, ordered_at: unixSeconds(orderedAt)))
    }

    static func removeOrderBody(deviceId: String, orderedAt: Date) throws -> Data {
        try encode(SecureDeviceRemoveOrder(device_key: nil, device_id: deviceId, ordered_at: unixSeconds(orderedAt)))
    }
}
