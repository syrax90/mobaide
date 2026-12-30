import Foundation

/// Port of Android `UserEventBus`: the user-scoped `ws/user-events`
/// channel, routing template/agent-presence events straight into
/// repository hooks (no public event stream — the repositories' state is
/// the observable surface).
///
/// Lifecycle invariants:
/// - Runs while `userOnly` OR `fullyConnected`; stops on
///   `unauthenticated` / `incompatibleServer`.
/// - Reacts to auth-state **changes only** (Android `authState.drop(1)`):
///   the replayed initial value is ignored, and the initial start comes
///   from the explicit `start()` call at app launch.
/// - Terminal socket closures drive the session: 4001/HTTP-401 →
///   `invalidateUserSession(.tokenRejected)`, 4010 → `.accountRemoved`,
///   4002 → `markIncompatibleServer`.
/// - On every (re)connect it best-effort reconciles agents + templates via
///   REST, recovering events missed while the socket was down (unlike the
///   agent bus, which relies on the server re-pushing a snapshot).
actor UserEventBus {
    private let webSocketFactory: WebSocketCoreFactory
    private let sessionManager: SessionManager
    private let userIdentityStore: UserIdentityStore
    private let tokenStore: TokenStore
    private let deviceIdentityStore: DeviceIdentityStore
    private let agentStatusApplier: any AgentStatusApplying
    private let templateSync: any TemplateSyncApplying
    private let shortcutSync: any ShortcutSyncApplying
    private let customTypeSync: any CustomTypeSyncApplying
    private let cloudVoiceSync: any CloudVoiceSyncApplying
    private let conversion: any FirstAgentPairedApplying

    private let connectionBroadcaster = Broadcaster<BusConnectionState>.stateFlow()
    private let attentionBroadcaster = Broadcaster<AttentionUserEvent>()

    private var core: WebSocketCore?
    /// `suspend()` closed the socket and nothing stopped the bus since.
    private var suspended = false
    private var consumeTask: Task<Void, Never>?
    private var lifecycleTask: Task<Void, Never>?

    init(
        webSocketFactory: WebSocketCoreFactory,
        sessionManager: SessionManager,
        userIdentityStore: UserIdentityStore,
        tokenStore: TokenStore,
        deviceIdentityStore: DeviceIdentityStore,
        agentStatusApplier: any AgentStatusApplying = NoOpAgentStatusApplier(),
        templateSync: any TemplateSyncApplying = NoOpTemplateSyncApplier(),
        shortcutSync: any ShortcutSyncApplying = NoOpShortcutSyncApplier(),
        customTypeSync: any CustomTypeSyncApplying = NoOpCustomTypeSyncApplier(),
        cloudVoiceSync: any CloudVoiceSyncApplying = NoOpCloudVoiceSyncApplier(),
        conversion: any FirstAgentPairedApplying = NoOpFirstAgentPairedApplier()
    ) {
        self.webSocketFactory = webSocketFactory
        self.sessionManager = sessionManager
        self.userIdentityStore = userIdentityStore
        self.tokenStore = tokenStore
        self.deviceIdentityStore = deviceIdentityStore
        self.agentStatusApplier = agentStatusApplier
        self.templateSync = templateSync
        self.shortcutSync = shortcutSync
        self.customTypeSync = customTypeSync
        self.cloudVoiceSync = cloudVoiceSync
        self.conversion = conversion
        connectionBroadcaster.emit(.disconnected)
    }

    nonisolated func connectionStates() -> AsyncStream<BusConnectionState> {
        connectionBroadcaster.subscribe()
    }

    /// Attention raised or cleared on any computer of the account, with valid
    /// IDs only, in arrival order. Not replayed: an event that arrives while
    /// nothing listens is gone.
    nonisolated func attentionEvents() -> AsyncStream<AttentionUserEvent> {
        attentionBroadcaster.subscribe()
    }

    /// Idempotent. Performs the initial connection attempt directly and
    /// binds subsequent starts/stops to auth-state *changes* only.
    func start() async {
        bindLifecycleIfNeeded()
        await startConnection()
    }

    /// Closes the socket before iOS suspends the app. The relay sends no push
    /// to a device that holds this socket, and it would count a suspended
    /// app's socket as live until its own ping times out.
    func suspend() async {
        guard core != nil else { return }
        await stopConnection()
        suspended = true
    }

    /// Opens the socket that `suspend()` closed. A bus that was already
    /// stopped (signed out, incompatible server) stays stopped.
    func resume() async {
        guard suspended else { return }
        suspended = false
        await startConnection()
    }

    private func bindLifecycleIfNeeded() {
        guard lifecycleTask == nil else { return }
        let stream = sessionManager.authStateChanges()
        lifecycleTask = Task { [weak self] in
            for await state in stream {
                guard let self else { return }
                switch state {
                case .userOnly, .fullyConnected:
                    await self.startConnection()
                case .unauthenticated:
                    await self.stopConnection()
                    // Cross-account isolation: drop cached agents/templates/
                    // shortcuts/custom types/cloud voice status so a different
                    // account signing in the same process never sees the
                    // previous user's data.
                    await self.agentStatusApplier.clear()
                    await self.templateSync.clear()
                    await self.shortcutSync.clear()
                    await self.customTypeSync.clear()
                    await self.cloudVoiceSync.clear()
                case .incompatibleServer:
                    await self.stopConnection()
                }
            }
        }
    }

    private func startConnection() async {
        guard core == nil, !suspended else { return }
        guard userIdentityStore.isUserLoggedIn() else {
            connectionBroadcaster.emit(.disconnected)
            return
        }

        connectionBroadcaster.emit(.connecting)
        let core = webSocketFactory.make(
            Self.urlProvider(
                tokenStore: tokenStore,
                userIdentityStore: userIdentityStore,
                deviceIdentityStore: deviceIdentityStore
            ),
            { [userIdentityStore] in userIdentityStore.isUserLoggedIn() }
        )
        self.core = core
        consumeTask = Task { [weak self] in
            for await event in core.events {
                guard let self else { return }
                await self.handle(event)
            }
        }
        await core.connect()
    }

    private func stopConnection() async {
        suspended = false
        consumeTask?.cancel()
        consumeTask = nil
        if let core {
            self.core = nil
            await core.disconnect()
        }
        connectionBroadcaster.emit(.disconnected)
    }

    private func handle(_ event: WebSocketEvent) async {
        switch event {
        case .connected:
            connectionBroadcaster.emit(.connected)
            await reconcileAfterConnect()
        case .disconnected, .error:
            connectionBroadcaster.emit(.connecting)
        case .message(let text):
            await route(text)
        case .binary:
            break
        case .tokenRejected:
            await sessionManager.invalidateUserSession(.tokenRejected)
        case .accountRemoved:
            await sessionManager.invalidateUserSession(.accountRemoved)
        case .incompatibleServer(let reason):
            await sessionManager.markIncompatibleServer(
                AuthState.IncompatibleServer(
                    reason: reason,
                    minClientVersion: 0,
                    storeUrl: AppConfig.appStoreURL,
                    storeFallbackUrl: AppConfig.appStoreFallbackURL
                )
            )
        }
    }

    private func reconcileAfterConnect() async {
        try? await agentStatusApplier.refreshAgents()
        try? await templateSync.refreshTemplates()
        try? await shortcutSync.refreshShortcuts()
        try? await customTypeSync.refreshCustomTypes()
        try? await customTypeSync.refreshModeOrder()
        await conversion.reconcileAfterConnect()
        // Off the stream: this answer can wait on the speech service, and the
        // events behind it must not.
        Task { [cloudVoiceSync] in try? await cloudVoiceSync.refreshCloudVoice() }
    }

    private func route(_ text: String) async {
        switch UserEnvelopeDemux.demux(text) {
        case .agentStatusChanged(let agentId, let online, let protocolVersion, let strictMode):
            await agentStatusApplier.updateAgentOnline(
                agentId: agentId, online: online, protocolVersion: protocolVersion, strictMode: strictMode
            )
        case .agentOrderUpdated(let agentIds):
            await agentStatusApplier.applyAgentOrder(agentIds)
        case .templateUpserted(let template):
            await templateSync.applyUpserted(template)
        case .templateDeleted(let templateId):
            await templateSync.applyDeleted(templateId: templateId)
        case .shortcutUpserted(let shortcut):
            await shortcutSync.applyUpserted(shortcut)
        case .shortcutDeleted(let shortcutId):
            await shortcutSync.applyDeleted(shortcutId: shortcutId)
        case .customTypeUpserted(let type):
            await customTypeSync.applyUpserted(type)
        case .customTypeDeleted(let typeId):
            await customTypeSync.applyDeleted(typeId: typeId)
            // The server cascades the type's saved shortcuts in the same
            // transaction without per-shortcut events — mirror it locally.
            await shortcutSync.purgeKind("custom_\(typeId)")
        case .sessionModeOrderUpdated(let order):
            await customTypeSync.applyModeOrder(order)
        case .cloudVoiceChanged(let payload):
            await cloudVoiceSync.applyEnginesChanged(payload)
        case .firstAgentPaired(let agentId):
            await conversion.firstAgentPaired(agentId: agentId)
        case .sessionAttention(let event):
            attentionBroadcaster.emit(.raised(event))
        case .sessionAttentionCleared(let agentId, let sessionId):
            attentionBroadcaster.emit(.cleared(agentId: agentId, sessionId: sessionId))
        case .none:
            break
        }
    }

    private static func urlProvider(
        tokenStore: TokenStore,
        userIdentityStore: UserIdentityStore,
        deviceIdentityStore: DeviceIdentityStore
    ) -> @Sendable () async throws -> String? {
        {
            guard let token = userIdentityStore.getUserAccessToken() else { return nil }
            // User-events is a user-scoped central-server channel. Before any
            // agent is connected (userOnly — no relay server URL on file),
            // fall back to the central server so
            // `agent.status_changed` / `template.*` still arrive; this is what
            // makes first-pair "waiting for online" and userOnly template live
            // sync work (Android parity: the user socket follows the login).
            let effectiveBase = tokenStore.getRelayServerUrl() ?? AppConfig.centralServerURL
            guard !effectiveBase.isEmpty else { return nil }
            let url = RelayRouting.webSocketURLString(
                relayServerURL: effectiveBase,
                path: "ws/user-events",
                token: token
            )
            // Tells the relay which device this socket delivers to, so an
            // attention push skips this device and still reaches the account's
            // others.
            return RelayRouting.appendQueryItem(
                to: url,
                name: "device_id",
                value: deviceIdentityStore.getOrCreateDeviceId()
            )
        }
    }
}

/// Demux for the user-scoped channel (Android `UserEventBus.handleMessage`).
/// Unknown types and malformed/undecodable payloads are silently ignored
/// (no `UnknownEnvelopeType` counterpart on this channel).
enum UserEnvelopeDemux {
    enum Action: Equatable, Sendable {
        case agentStatusChanged(agentId: String, online: Bool, protocolVersion: Int?, strictMode: Bool? = nil)
        case agentOrderUpdated(agentIds: [String])
        case templateUpserted(TemplateDto)
        case templateDeleted(templateId: String)
        case shortcutUpserted(ShortcutDto)
        case shortcutDeleted(shortcutId: String)
        case customTypeUpserted(CustomAgentTypeDto)
        case customTypeDeleted(typeId: String)
        case sessionModeOrderUpdated(SessionModeOrderDto)
        case cloudVoiceChanged(CloudVoiceChangedPayload)
        case firstAgentPaired(agentId: String)
        case sessionAttention(SessionAttentionUserEvent)
        case sessionAttentionCleared(agentId: String, sessionId: String)
        case none
    }

    static func demux(_ text: String) -> Action {
        guard let envelope = EventEnvelope(text: text), let data = envelope.payloadData else {
            return .none
        }
        switch envelope.type {
        case "agent.status_changed":
            guard let payload = try? WireJSON.decoder().decode(AgentStatusChangedPayload.self, from: data) else {
                return .none
            }
            return .agentStatusChanged(
                agentId: payload.agent_id,
                online: payload.online,
                protocolVersion: payload.agent_protocol_version,
                strictMode: payload.strict_mode
            )
        case "agent_order.updated":
            guard let payload = try? WireJSON.decoder().decode(AgentOrderUpdatedPayload.self, from: data) else {
                return .none
            }
            return .agentOrderUpdated(agentIds: payload.agent_ids)
        case "template.created", "template.updated":
            guard let template = try? WireJSON.decoder().decode(TemplateDto.self, from: data) else {
                return .none
            }
            return .templateUpserted(template)
        case "template.deleted":
            guard let payload = try? WireJSON.decoder().decode(TemplateDeletedPayload.self, from: data) else {
                return .none
            }
            return .templateDeleted(templateId: payload.template_id)
        case "shortcut.created", "shortcut.updated":
            guard let shortcut = try? WireJSON.decoder().decode(ShortcutDto.self, from: data) else {
                return .none
            }
            return .shortcutUpserted(shortcut)
        case "shortcut.deleted":
            guard let payload = try? WireJSON.decoder().decode(ShortcutDeletedPayload.self, from: data) else {
                return .none
            }
            return .shortcutDeleted(shortcutId: payload.shortcut_id)
        case "custom_type.created", "custom_type.updated":
            guard let type = try? WireJSON.decoder().decode(CustomAgentTypeDto.self, from: data) else {
                return .none
            }
            return .customTypeUpserted(type)
        case "custom_type.deleted":
            guard let payload = try? WireJSON.decoder().decode(CustomTypeDeletedPayload.self, from: data) else {
                return .none
            }
            return .customTypeDeleted(typeId: payload.id)
        case "session_mode_order.updated":
            guard let order = try? WireJSON.decoder().decode(SessionModeOrderDto.self, from: data) else {
                return .none
            }
            return .sessionModeOrderUpdated(order)
        case "cloud_voice.changed":
            guard let payload = try? WireJSON.decoder().decode(CloudVoiceChangedPayload.self, from: data) else {
                return .none
            }
            return .cloudVoiceChanged(payload)
        case "account.first_agent_paired":
            guard let payload = try? WireJSON.decoder().decode(FirstAgentPairedPayload.self, from: data) else {
                return .none
            }
            return .firstAgentPaired(agentId: payload.agent_id)
        case "session.attention":
            guard let event = try? WireJSON.decoder().decode(SessionAttentionUserEvent.self, from: data) else {
                return .none
            }
            // Both IDs go into the alert's tap and from there into routes and
            // the agent switch.
            guard WireID.isValidAgentId(event.agent_id), WireID.isValidSessionId(event.session_id) else {
                return .none
            }
            return .sessionAttention(event)
        case "session.attention_cleared":
            guard let event = try? WireJSON.decoder().decode(SessionAttentionClearedUserEvent.self, from: data),
                  WireID.isValidAgentId(event.agent_id), WireID.isValidSessionId(event.session_id) else {
                return .none
            }
            return .sessionAttentionCleared(agentId: event.agent_id, sessionId: event.session_id)
        default:
            return .none
        }
    }
}
