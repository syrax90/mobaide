import Foundation
import UIKit
import UserNotifications

/// Manual composition root (no DI framework — Android Hilt's
/// SingletonComponent becomes explicit wiring). Everything is built once
/// in dependency order; `start()` is called from the app entry point and
/// binds the observable mirror plus both event buses.
@MainActor
final class AppContainer {
    let tokenStore: TokenStore
    let userIdentityStore: UserIdentityStore
    let connectionStore: ConnectionStore
    let deviceIdentityStore: DeviceIdentityStore
    let preferencesStore: PreferencesStore
    let terminalDisplayStore: TerminalDisplayStore
    let themeStore: ThemeStore
    let trustKeyPinning: TrustKeyPinning
    let secureChannelKeyring: SecureChannelKeyring
    let secureChannelStatus: SecureChannelStatus
    let enrolmentPrompt: EnrolmentPrompt
    let secureEnrolment: SecureEnrolment
    let secureRequests: SecureRequestRouter
    let secureTransports: SecureTransportFactory
    let secureOrderQueue: SecureOrderQueue
    let secureDeviceOrders: SecureDeviceOrders
    let sessionManager: SessionManager
    let agentTokenProvider: SessionAgentTokenProvider
    let userTokenProvider: SessionUserTokenProvider
    let sessionInvalidator: SessionInvalidatorAdapter
    let agentAPI: AgentAPI
    let centralAPI: CentralAPI
    let agentEventBus: AgentEventBus
    let userEventBus: UserEventBus
    /// The events channels of the account's other online agents, for the
    /// sessions panel.
    let otherAgentChannels: OtherAgentChannels
    let sessionsPanelFolds: SessionsPanelFolds
    let workspaceOrderSaves: WorkspaceOrderSaves
    let autoResumeClaim: AutoResumeClaim
    let agentPairedConversion: AgentPairedConversion
    let authRepository: AuthRepository
    let signInService: SignInService
    let versionGate: VersionGateRepository
    let mailComposer: any MailComposing
    let foregroundSessionTracker: ForegroundSessionTracker
    let reviewPromptCoordinator: ReviewPromptCoordinator
    let sessionRepository: SessionRepository
    let workspacesRepository: WorkspacesRepository
    let voiceRepository: VoiceRepository
    let agentSettingsRepository: AgentSettingsRepository
    let previewRepository: PreviewRepository
    let pathSuggestionRepository: PathSuggestionRepository
    let autoScanRepository: AutoScanRepository
    let agentRepository: AgentRepository
    let templatesRepository: TemplatesRepository
    let shortcutsRepository: ShortcutsRepository
    let customAgentTypesRepository: CustomAgentTypesRepository
    let cloudVoiceRepository: CloudVoiceRepository
    let deviceRepository: DeviceRepository
    let terminalSessionStore: TerminalSessionStore
    let chatSessionStore: ChatSessionStore
    let router: Router
    let authStateModel: AuthStateModel
    let notificationService: NotificationService
    let attentionCoordinator: AttentionCoordinator
    let deepLinkCoordinator: DeepLinkCoordinator
    let appLifecycleController: AppLifecycleController
    let pushRegistrationCoordinator: PushRegistrationCoordinator
    let notificationNameCacheRecorder: NotificationNameCacheRecorder

    private let secureChannelReports: AsyncStream<SecureChannelReport>
    private var started = false

    init() {
        let tokenStore = TokenStore(
            keychain: SecItemKeychainStore(service: TokenStore.service)
        )
        let userIdentityStore = UserIdentityStore(
            keychain: SecItemKeychainStore(service: UserIdentityStore.service)
        )
        let connectionStore = ConnectionStore(
            keychain: SecItemKeychainStore(service: ConnectionStore.service)
        )
        let deviceIdentityStore = DeviceIdentityStore(
            keychain: SecItemKeychainStore(
                service: DeviceIdentityStore.service,
                accessibility: .afterFirstUnlockThisDeviceOnly
            )
        )
        let preferencesStore = PreferencesStore()
        let terminalDisplayStore = TerminalDisplayStore(preferences: preferencesStore)
        let themeStore = ThemeStore(preferences: preferencesStore)
        let trustKeyPinning = TrustKeyPinning()

        tokenStore.clearCredentialsWithoutRelay()
        let initialState = AuthState.initial(
            tokenStore: tokenStore,
            userIdentityStore: userIdentityStore
        )
        // Signed-out launch: agent credentials and saved profiles must not
        // outlive the user session, including ones older builds left behind.
        if initialState == .unauthenticated {
            tokenStore.clear()
            connectionStore.clear()
        }
        let secureChannelKeyring = SecureChannelKeyring(userIdentityStore: userIdentityStore)
        let notificationNameCacheFiles = NotificationNameCacheFiles()
        let sessionManager = SessionManager(
            tokenStore: tokenStore,
            userIdentityStore: userIdentityStore,
            preferencesStore: preferencesStore,
            connectionStore: connectionStore,
            secureChannelKeys: secureChannelKeyring,
            notificationNameCache: notificationNameCacheFiles,
            initialState: initialState
        )
        // Every WebSocket and every API call to an agent goes through these
        // two: for an agent with a pinned key they open only secure connections.
        let secureChannelReporter = SecureChannelReporter()
        let secureTransports = SecureTransportFactory(
            keyring: secureChannelKeyring,
            device: { [deviceIdentityStore] in
                SecureDeviceIdentity(
                    id: deviceIdentityStore.getOrCreateDeviceId(),
                    name: deviceIdentityStore.getDeviceName()
                )
            },
            reporter: secureChannelReporter
        )
        let secureRequests = SecureRequestRouter(keyring: secureChannelKeyring, transports: secureTransports)
        let secureOrderQueue = SecureOrderQueue()

        let agentTokenProvider = SessionAgentTokenProvider(
            tokenStore: tokenStore,
            sessionManager: sessionManager
        )
        let userTokenProvider = SessionUserTokenProvider(userIdentityStore: userIdentityStore)
        let sessionInvalidator = SessionInvalidatorAdapter(sessionManager: sessionManager)

        let agentAPI = AgentAPI(
            agent: { [tokenStore] in
                guard let relay = tokenStore.getRelayServerUrl(), let agentId = tokenStore.getAgentId() else {
                    return nil
                }
                return RelayRouting.AgentAddress(relayServerURL: relay, agentId: agentId)
            },
            tokens: agentTokenProvider,
            secure: secureRequests
        )
        let centralAPI = CentralAPI(
            centralServerURL: AppConfig.centralServerURL,
            sessionInvalidator: sessionInvalidator
        )

        let agentRepository = AgentRepository(
            centralAPI: centralAPI,
            userIdentityStore: userIdentityStore
        )
        let templatesRepository = TemplatesRepository(
            centralAPI: centralAPI,
            userIdentityStore: userIdentityStore
        )
        let shortcutsRepository = ShortcutsRepository(
            centralAPI: centralAPI,
            userIdentityStore: userIdentityStore
        )
        let customAgentTypesRepository = CustomAgentTypesRepository(
            centralAPI: centralAPI,
            userIdentityStore: userIdentityStore,
            agentAPI: agentAPI,
            connectedAgentId: { [tokenStore] in tokenStore.getAgentId() }
        )
        let cloudVoiceRepository = CloudVoiceRepository(
            centralAPI: centralAPI,
            userIdentityStore: userIdentityStore
        )
        let deviceRepository = DeviceRepository(
            centralAPI: centralAPI,
            userIdentityStore: userIdentityStore
        )

        let agentPairedConversion = AgentPairedConversion(
            sink: FirebaseAnalyticsSink(),
            fetchMe: { [centralAPI] token in try await centralAPI.me(userToken: token) },
            userIdentityStore: userIdentityStore,
            state: ConversionStateStore()
        )

        let webSocketFactory = WebSocketCoreFactory.live(transportFactory: secureTransports)
        let agentEventBus = AgentEventBus(
            webSocketFactory: webSocketFactory,
            sessionManager: sessionManager,
            tokenStore: tokenStore
        )
        let userEventBus = UserEventBus(
            webSocketFactory: webSocketFactory,
            sessionManager: sessionManager,
            userIdentityStore: userIdentityStore,
            tokenStore: tokenStore,
            deviceIdentityStore: deviceIdentityStore,
            agentStatusApplier: agentRepository,
            templateSync: templatesRepository,
            shortcutSync: shortcutsRepository,
            customTypeSync: customAgentTypesRepository,
            cloudVoiceSync: cloudVoiceRepository,
            conversion: agentPairedConversion
        )

        let authRepository = AuthRepository(
            centralAPI: centralAPI,
            tokenStore: tokenStore,
            userIdentityStore: userIdentityStore,
            sessionManager: sessionManager,
            connectionStore: connectionStore,
            deviceIdentityStore: deviceIdentityStore
        )

        self.tokenStore = tokenStore
        self.userIdentityStore = userIdentityStore
        self.connectionStore = connectionStore
        self.deviceIdentityStore = deviceIdentityStore
        self.preferencesStore = preferencesStore
        self.terminalDisplayStore = terminalDisplayStore
        self.themeStore = themeStore
        self.trustKeyPinning = trustKeyPinning
        self.secureChannelKeyring = secureChannelKeyring
        self.secureChannelReports = secureChannelReporter.reports
        self.secureRequests = secureRequests
        self.secureTransports = secureTransports
        self.secureOrderQueue = secureOrderQueue
        let secureChannelStatus = SecureChannelStatus(
            keyring: secureChannelKeyring,
            orderQueue: secureOrderQueue,
            isAgentOnline: { [agentRepository] agentId in agentRepository.agent(id: agentId)?.online == true }
        )
        self.secureChannelStatus = secureChannelStatus
        self.enrolmentPrompt = EnrolmentPrompt(keyring: secureChannelKeyring, status: secureChannelStatus)
        // A token for a computer that is not the connected one: an agent
        // switch, the channels of other agents, the enrolment connection, and
        // the order connections of device management.
        let mintAgentToken: @Sendable (_ userToken: String, _ agentId: String) async throws -> String = {
            [centralAPI, deviceIdentityStore] userToken, agentId in
            try await centralAPI.getMobileTokens(
                userToken: userToken,
                agentId: agentId,
                request: MobileTokenRequest(
                    mobile_device_id: deviceIdentityStore.getOrCreateDeviceId(),
                    mobile_device_name: deviceIdentityStore.getDeviceName(),
                    platform: "ios"
                )
            ).access_token
        }
        let secureRelayURL: @Sendable () -> String = { [tokenStore] in
            tokenStore.getRelayServerUrl() ?? AppConfig.centralServerURL
        }
        self.otherAgentChannels = OtherAgentChannels(
            webSocketFactory: webSocketFactory,
            authStates: { sessionManager.authStates() },
            isAuthenticated: { await sessionManager.isLoggedIn() },
            relayServerURL: secureRelayURL,
            // Not stored: the connected agent's credentials stay as they are.
            mintToken: { [userIdentityStore] agentId in
                guard let userToken = userIdentityStore.getUserAccessToken() else {
                    throw APIError(code: 401, errorBody: "Not signed in")
                }
                return try await mintAgentToken(userToken, agentId)
            },
            client: agentAPI.client,
            secure: secureRequests,
            blockMessage: { [agentRepository] agentId in
                let state = secureChannelStatus.state(
                    agentId: agentId,
                    protocolVersion: agentRepository.agent(id: agentId)?.agent_protocol_version
                )
                return state.isBlocking ? SecureChannelCopy.line(state) : nil
            }
        )
        self.sessionsPanelFolds = SessionsPanelFolds(preferences: preferencesStore)
        let autoResumeClaim = AutoResumeClaim()
        self.autoResumeClaim = autoResumeClaim
        self.secureEnrolment = SecureEnrolment(
            keyring: secureChannelKeyring,
            transports: secureTransports,
            requests: secureRequests,
            sessionManager: sessionManager,
            userIdentityStore: userIdentityStore,
            tokenStore: tokenStore,
            agentTokens: agentTokenProvider,
            mintToken: mintAgentToken,
            relayServerURL: secureRelayURL
        )
        let secureDeviceOrders = SecureDeviceOrders(
            keyring: secureChannelKeyring,
            requests: secureRequests,
            queue: secureOrderQueue,
            tokenStore: tokenStore,
            agentTokens: agentTokenProvider,
            userToken: { [userIdentityStore] in userIdentityStore.getUserAccessToken() },
            mintToken: mintAgentToken,
            relayServerURL: secureRelayURL
        )
        self.secureDeviceOrders = secureDeviceOrders
        // Each requests connection that opens to an agent sends the orders
        // that wait for it (PROTOCOL.md, "Secure channel order queue").
        secureRequests.onRequestsConnectionOpened { [secureDeviceOrders] agentId, _, token in
            secureDeviceOrders.requestsConnectionOpened(agentId: agentId, token: token)
        }
        self.sessionManager = sessionManager
        self.agentTokenProvider = agentTokenProvider
        self.userTokenProvider = userTokenProvider
        self.sessionInvalidator = sessionInvalidator
        self.agentAPI = agentAPI
        self.centralAPI = centralAPI
        self.agentEventBus = agentEventBus
        self.userEventBus = userEventBus
        self.agentPairedConversion = agentPairedConversion
        self.agentRepository = agentRepository
        self.templatesRepository = templatesRepository
        self.shortcutsRepository = shortcutsRepository
        self.customAgentTypesRepository = customAgentTypesRepository
        self.cloudVoiceRepository = cloudVoiceRepository
        self.deviceRepository = deviceRepository
        self.authRepository = authRepository
        self.signInService = SignInService(
            google: GoogleSignInClient(),
            apple: AppleSignInClient(),
            authRepository: authRepository
        )
        self.versionGate = VersionGateRepository(
            centralAPI: centralAPI,
            sessionManager: sessionManager
        )
        self.mailComposer = LiveMailComposer()
        let foregroundSessionTracker = ForegroundSessionTracker()
        self.foregroundSessionTracker = foregroundSessionTracker
        let reviewPromptCoordinator = ReviewPromptCoordinator(
            preferencesStore: preferencesStore,
            foregroundSessionTracker: foregroundSessionTracker
        )
        self.reviewPromptCoordinator = reviewPromptCoordinator
        let terminalSessionStore = TerminalSessionStore(
            webSocketFactory: webSocketFactory,
            sessionManager: sessionManager,
            tokenStore: tokenStore,
            centralAPI: centralAPI,
            userTokenProvider: userTokenProvider,
            foregroundSessionTracker: foregroundSessionTracker,
            preferencesStore: preferencesStore,
            shortcutsRepository: shortcutsRepository,
            reviewPrompt: reviewPromptCoordinator
        )
        self.terminalSessionStore = terminalSessionStore
        self.chatSessionStore = ChatSessionStore(
            webSocketFactory: webSocketFactory,
            sessionManager: sessionManager,
            tokenStore: tokenStore,
            foregroundSessionTracker: foregroundSessionTracker,
            reviewPrompt: reviewPromptCoordinator,
            listSessionFiles: { [agentAPI] sessionId, query in
                try await agentAPI.listSessionFiles(
                    sessionId: sessionId, q: query, limit: ChatMentions.suggestionsLimit
                ).entries
            }
        )
        let sessionRepository = SessionRepository(
            agentAPI: agentAPI,
            agentEventBus: agentEventBus,
            terminalSessionStore: terminalSessionStore,
            sessionManager: sessionManager
        )
        self.sessionRepository = sessionRepository
        // Assigned post-init because SessionRepository takes the store in its
        // own init; weak so the store → closure → repository → store loop
        // never retains.
        terminalSessionStore.sessionKindResolver = { [weak sessionRepository, agentAPI] sessionId in
            guard let sessionRepository else { return nil }
            if let known = sessionRepository.currentSessions
                .first(where: { $0.session_id == sessionId })?.kind {
                return known
            }
            // Read-only fetch on purpose: SessionRepository.listSessions()
            // publishes the REST snapshot and evicts terminal models absent
            // from it, so a stale response on this hot cold-start path could
            // disconnect a session created meanwhile.
            let list = try? await agentAPI.listSessions()
            return list?.first(where: { $0.session_id == sessionId })?.kind
        }
        self.workspacesRepository = WorkspacesRepository(
            agentAPI: agentAPI,
            agentEventBus: agentEventBus,
            sessionManager: sessionManager
        )
        self.workspaceOrderSaves = WorkspaceOrderSaves(
            workspacesRepository: workspacesRepository,
            otherAgentChannels: otherAgentChannels,
            connectedAgentId: { [tokenStore] in tokenStore.getAgentId() }
        )
        self.voiceRepository = VoiceRepository(
            agentAPI: agentAPI,
            agentEventBus: agentEventBus,
            sessionManager: sessionManager
        )
        self.agentSettingsRepository = AgentSettingsRepository(
            agentAPI: agentAPI,
            agentEventBus: agentEventBus,
            sessionManager: sessionManager
        )
        self.previewRepository = PreviewRepository(
            agentAPI: agentAPI,
            agentEventBus: agentEventBus,
            sessionManager: sessionManager
        )
        self.pathSuggestionRepository = PathSuggestionRepository(agentAPI: agentAPI, tokenStore: tokenStore)
        let autoScanWsClient = AutoScanWsClient(
            webSocketFactory: webSocketFactory,
            urlProvider: AutoScanWsClient.liveURLProvider(tokenStore: tokenStore, sessionManager: sessionManager),
            isAuthenticated: AutoScanWsClient.liveIsAuthenticated(sessionManager: sessionManager)
        )
        self.autoScanRepository = AutoScanRepository(
            agentAPI: agentAPI,
            agentEventBus: agentEventBus,
            wsClient: autoScanWsClient,
            sessionManager: sessionManager
        )
        self.router = Router()
        self.authStateModel = AuthStateModel(initial: initialState)

        let deepLinkCoordinator = DeepLinkCoordinator(
            router: self.router,
            authStates: { sessionManager.authStates() },
            initialAuthState: initialState,
            connectedAgentId: { [tokenStore] in tokenStore.getAgentId() },
            switchAgent: { [agentRepository, authRepository, deviceIdentityStore] agentId in
                // `connectAgentViaRelay` clears the current agent's credentials
                // before it validates anything, so an id we cannot vouch for must
                // fail here rather than cost a live connection to learn nothing.
                // From a fresh list: the cache keeps an agent removed elsewhere.
                guard let agent = try await agentRepository.resolveFreshAgent(id: agentId) else {
                    throw APIError(code: -1, errorBody: "that agent is no longer available")
                }
                try await authRepository.connectAgentViaRelay(
                    agentId: agent.agent_id,
                    friendlyName: agent.name,
                    deviceId: deviceIdentityStore.getOrCreateDeviceId(),
                    deviceName: deviceIdentityStore.getDeviceName()
                )
            },
            autoResumeClaim: autoResumeClaim,
            // A drawer tap asks before the switch drops the live connection.
            isAgentOnline: { [agentRepository] agentId in
                try await agentRepository.resolveFreshAgent(id: agentId)?.online == true
            }
        )
        self.deepLinkCoordinator = deepLinkCoordinator
        let notificationService = NotificationService(
            tracker: foregroundSessionTracker,
            onTap: { [deepLinkCoordinator] sessionId, agentId in
                deepLinkCoordinator.handleTap(sessionId: sessionId, agentId: agentId)
            }
        )
        self.notificationService = notificationService
        notificationService.registerCategories()
        let permissionAnswerSender = PermissionAnswerSender(
            agentAPI: agentAPI,
            centralAPI: centralAPI,
            tokenStore: tokenStore,
            userIdentityStore: userIdentityStore,
            deviceIdentityStore: deviceIdentityStore
        )
        let permissionActionHandler = PermissionActionHandler(
            send: { action in try await permissionAnswerSender.send(action) },
            presenter: notificationService,
            secureBlock: { [secureChannelStatus = self.secureChannelStatus, agentRepository, tokenStore] action in
                guard let agentId = action.agentId ?? tokenStore.getAgentId() else { return nil }
                let state = secureChannelStatus.state(
                    agentId: agentId, protocolVersion: agentRepository.agent(id: agentId)?.agent_protocol_version
                )
                return state.isBlocking ? state : nil
            }
        )
        notificationService.setOnAction { action in
            await permissionActionHandler.handle(action)
        }
        let attentionCoordinator = AttentionCoordinator(
            eventStream: { agentEventBus.events() },
            otherAttentions: { userEventBus.attentionEvents() },
            authStates: { sessionManager.authStates() },
            presenter: notificationService,
            snapshot: { [sessionRepository = self.sessionRepository] in
                try await sessionRepository.listSessions()
            },
            seen: AttentionSeenStore(
                preferences: preferencesStore,
                agentKey: { [tokenStore] in tokenStore.getAgentId() }
            ),
            connectedAgentId: { [tokenStore] in tokenStore.getAgentId() }
        )
        self.attentionCoordinator = attentionCoordinator
        // Late-bound because the coordinator takes the service as its presenter:
        // a granted prompt recovers the alerts `post` dropped while
        // authorization was undecided, whichever request won the grant.
        notificationService.setOnAuthorizationGranted { [attentionCoordinator] in
            Task { @MainActor in attentionCoordinator.authorizationGranted() }
        }
        self.notificationNameCacheRecorder = NotificationNameCacheRecorder(
            writer: NotificationNameCacheWriter(
                files: notificationNameCacheFiles,
                signedInUserId: { [userIdentityStore] in userIdentityStore.getUserId() }
            ),
            authStates: { sessionManager.authStates() },
            sessions: { [sessionRepository] in sessionRepository.sessions() },
            agents: { [agentRepository] in agentRepository.agents() },
            signedInUserId: { [userIdentityStore] in userIdentityStore.getUserId() },
            connectedAgentId: { [tokenStore] in tokenStore.getAgentId() }
        )
        self.appLifecycleController = AppLifecycleController(
            coordinator: attentionCoordinator,
            agentEventBus: agentEventBus,
            terminalSessionStore: terminalSessionStore,
            onSuspend: { await userEventBus.suspend() },
            // A request channel that was open when the app was suspended is
            // dead; one that stayed awake still runs calls. Another agent's
            // events socket can be dead too, and `forceReconnect()` does not
            // cover it.
            onResume: { [
                secureRequests, secureTransports, otherAgentChannels = self.otherAgentChannels,
            ] mayHaveBeenSuspended in
                secureTransports.enforceConfirmLimits()
                if mayHaveBeenSuspended {
                    await secureRequests.closeAll()
                }
                await userEventBus.resume()
                await otherAgentChannels.reconnectAll()
            }
        )
        secureChannelStatus.onRetry = { [agentEventBus] in
            Task { await agentEventBus.forceReconnect() }
        }
        self.pushRegistrationCoordinator = PushRegistrationCoordinator(
            authStates: { sessionManager.authStates() },
            requestRegistration: {
                UIApplication.shared.registerForRemoteNotifications()
            },
            register: { [deviceRepository, deviceIdentityStore] tokenHex in
                try await deviceRepository.registerPushToken(
                    deviceId: deviceIdentityStore.getOrCreateDeviceId(),
                    token: tokenHex,
                    environment: PushEnvironment.detect()
                )
            },
            unregisterRequest: {
                [centralAPI, userIdentityStore, deviceIdentityStore] in
                guard let userToken = userIdentityStore.getUserAccessToken()
                else { return nil }
                let deviceId = deviceIdentityStore.getOrCreateDeviceId()
                return {
                    try await centralAPI.unregisterPushToken(
                        userToken: userToken, deviceId: deviceId
                    )
                }
            }
        )
        // Register the delegate in init (not start()) so a cold-start
        // notification tap, delivered during launch, is not dropped.
        UNUserNotificationCenter.current().delegate = notificationService
    }

    /// The approving side of a device approval, for one sheet.
    func makeDeviceApprovalModel() -> DeviceApprovalModel {
        DeviceApprovalModel(approval: SecureDeviceApproval(
            keyring: secureChannelKeyring,
            orders: secureDeviceOrders,
            centralAPI: centralAPI,
            userIdentityStore: userIdentityStore,
            deviceName: { [deviceIdentityStore] in deviceIdentityStore.getDeviceName() },
            loadAgents: { [agentRepository] in
                try await agentRepository.refreshAgents()
                return await agentRepository.currentAgents
            },
            secureState: { [secureChannelStatus] agent in secureChannelStatus.state(of: agent) }
        ))
    }

    /// The new device's side of a device approval, for one sheet.
    func makeDeviceLinkModel() -> DeviceLinkModel {
        DeviceLinkModel(
            linking: SecureDeviceLinking(
                keyring: secureChannelKeyring,
                centralAPI: centralAPI,
                userIdentityStore: userIdentityStore,
                sessionManager: sessionManager,
                orderQueue: secureOrderQueue,
                transports: secureTransports,
                requests: secureRequests,
                orders: secureDeviceOrders,
                deviceId: { [deviceIdentityStore] in deviceIdentityStore.getOrCreateDeviceId() },
                deviceName: { [deviceIdentityStore] in deviceIdentityStore.getDeviceName() }
            ),
            secureChannelStatus: secureChannelStatus,
            agentName: { [agentRepository] agentId in agentRepository.agent(id: agentId)?.name },
            refreshAgents: { [agentRepository] in try? await agentRepository.refreshAgents() }
        )
    }

    /// Hands the APNs token callbacks to the registration coordinator. Called
    /// from the app entry point (the adaptor-backed delegate lives there);
    /// the delegate replays a token that arrived before this wiring.
    func attachPushDelegate(_ delegate: PushAppDelegate) {
        delegate.onToken = { [pushRegistrationCoordinator] tokenHex in
            pushRegistrationCoordinator.tokenReceived(tokenHex)
        }
    }

    /// Idempotent app-launch bootstrap (Android `MainActivity.onCreate`
    /// parity: both buses started unconditionally; each self-gates on the
    /// auth state).
    func start() async {
        guard !started else { return }
        started = true
        reviewPromptCoordinator.recordLaunch()
        authStateModel.bind(to: sessionManager)
        // The device key of an account that signed in before this version.
        await sessionManager.prepareSecureChannelKeys()
        secureChannelStatus.start(reports: secureChannelReports, authStates: sessionManager.authStates())
        Task { [sessionManager, secureRequests, secureDeviceOrders, secureTransports] in
            for await state in sessionManager.authStateChanges() where state == .unauthenticated {
                secureTransports.strictMode.forgetAll()
                await secureDeviceOrders.forgetTokens()
                await secureRequests.closeAll()
            }
        }
        #if DEBUG
        let devEnrolment = DevEnrolment(
            enrolment: secureEnrolment,
            keyring: secureChannelKeyring,
            status: secureChannelStatus,
            prompt: enrolmentPrompt,
            agentRepository: agentRepository,
            authStates: { [sessionManager] in sessionManager.authStates() }
        )
        Task { await devEnrolment.run() }
        #endif
        // An agent that the list shows online gets the orders that wait for it.
        // The strict mode hints of the list reach the gate and the status.
        Task { [
            agentRepository, secureDeviceOrders, secureTransports, secureChannelStatus, enrolmentPrompt,
            agentEventBus, tokenStore,
        ] in
            var hinted: Set<String> = []
            for await agents in agentRepository.agents() {
                let strict = Set(agents.filter(\.strict_mode).map(\.agent_id))
                secureTransports.strictMode.setStrictHints(strict)
                secureChannelStatus.setStrictHints(strict)
                enrolmentPrompt.update(agents: agents)
                // The connected computer left strict mode: its events connection tries at once.
                if let connected = tokenStore.getAgentId(), hinted.contains(connected), !strict.contains(connected) {
                    await agentEventBus.forceReconnect()
                }
                hinted = strict
                await secureDeviceOrders.flushOnline(agents)
            }
        }
        // Until the list of the account answered once, a plaintext connection
        // waits for its strict mode hints; a new account waits again.
        Task { [agentRepository, secureTransports] in
            for await read in agentRepository.listReads() where read {
                let strict = Set(agentRepository.currentAgents.filter(\.strict_mode).map(\.agent_id))
                secureTransports.strictMode.hintsRead(strict)
            }
        }
        // Only a sign-in after a sign-out: the first state is the replayed one,
        // and the gate's own timer already covers the cold start.
        Task { [sessionManager, secureTransports] in
            var previous: AuthState?
            for await state in sessionManager.authStates() {
                let nowSignedIn = state == .userOnly || state == .fullyConnected
                if nowSignedIn, previous == .unauthenticated {
                    secureTransports.strictMode.accountChanged()
                }
                previous = state
            }
        }
        // Launch-time version gate (pre-WebSocket, Android `onResume` parity):
        // flips to the upgrade takeover when the server speaks a wire protocol
        // this build cannot. Non-blocking — a network error is a no-op.
        Task { await versionGate.probe() }
        sessionRepository.start()
        chatSessionStore.start(sessions: sessionRepository.sessions())
        workspacesRepository.start()
        voiceRepository.start()
        agentSettingsRepository.start()
        previewRepository.start()
        autoScanRepository.start()
        customAgentTypesRepository.start(
            agentEvents: agentEventBus.events(),
            authStates: sessionManager.authStates()
        )
        otherAgentChannels.start()
        attentionCoordinator.start()
        notificationNameCacheRecorder.start()
        deepLinkCoordinator.start()
        pushRegistrationCoordinator.start()
        await agentEventBus.start()
        // Armed before the user socket's first connect can reconcile.
        await agentPairedConversion.armIfNeeded()
        await userEventBus.start()
    }
}
