package com.mobaide.app.di

import android.content.Context
import com.mobaide.app.BuildConfig
import com.mobaide.app.data.analytics.AgentPairedConversion
import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.events.OtherAgentChannels
import com.mobaide.app.data.events.asAgentEventsSocket
import com.mobaide.app.data.events.UserEventBus
import com.mobaide.app.data.local.PreferencesStore
import com.mobaide.app.data.network.AutoScanWsClient
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.PreviewRelayApi
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.WebSocketManager
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AgentSettingsRepository
import com.mobaide.app.data.repository.AgentUpdateRepository
import com.mobaide.app.data.repository.AgentVersionMonitor
import com.mobaide.app.data.repository.AuthRepository
import com.mobaide.app.data.repository.AutoScanRepository
import com.mobaide.app.data.repository.CloudVoiceRepository
import com.mobaide.app.data.repository.ComputerCustomTypesRepository
import com.mobaide.app.data.repository.CustomAgentTypesRepository
import com.mobaide.app.data.repository.DeviceRepository
import com.mobaide.app.data.repository.GitRepository
import com.mobaide.app.data.repository.LinearMetadataRepository
import com.mobaide.app.data.repository.PathSuggestionRepository
import com.mobaide.app.data.repository.PreviewRepository
import com.mobaide.app.data.repository.WorkspacesRepository
import com.mobaide.app.data.repository.VoiceRepository
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.data.repository.ShortcutsRepository
import com.mobaide.app.data.repository.TemplatesRepository
import com.mobaide.app.data.repository.VersionGateRepository
import com.mobaide.app.data.securechannel.SecureChannelManager
import com.mobaide.app.data.securechannel.SecureDialer
import com.mobaide.app.data.securechannel.SecureSocketOpener
import com.mobaide.app.data.security.TrustKeyPinning
import com.mobaide.app.notifications.AttentionNotifier
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.android.qualifiers.ApplicationContext
import dagger.hilt.components.SingletonComponent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import okhttp3.OkHttpClient
import javax.inject.Named
import javax.inject.Singleton

@Module
@InstallIn(SingletonComponent::class)
object RepositoryModule {

    @Provides
    @Singleton
    fun provideRestApi(client: OkHttpClient, tokenStore: TokenStore): RestApi {
        return RestApi(client, tokenStore)
    }

    @Provides
    @Singleton
    fun provideWebSocketManager(
        client: OkHttpClient,
        @Named("user") userClient: OkHttpClient,
        tokenStore: TokenStore,
        sessionManager: SessionManager,
        userIdentityStore: UserIdentityStore,
        secureChannelManager: SecureChannelManager,
        secureDialer: SecureDialer,
        secureSockets: SecureSocketOpener,
    ): WebSocketManager {
        return WebSocketManager(
            client = client,
            tokenStore = tokenStore,
            sessionManager = sessionManager,
            userIdentityStore = userIdentityStore,
            userClient = userClient,
            secureDialer = secureDialer,
            secureSockets = secureSockets,
            strictModeGate = secureChannelManager,
        ).also { manager ->
            // A new pin moves each live connection of that agent to the secure
            // route at once: those of the connected agent, and the sessions
            // panel's channel to it when it is another agent.
            secureChannelManager.addPolicyListener { agentId ->
                if (agentId == null || agentId == tokenStore.getAgentId()) manager.reconnectAgentConnections()
                manager.reconnectOtherAgentConnections(agentId)
            }
            // The agent answered the approval ticket of this device: the
            // connections that waited for that answer open now.
            secureChannelManager.addTicketListener { agentId ->
                if (agentId == tokenStore.getAgentId()) manager.reconnectAgentConnections()
                manager.reconnectOtherAgentConnections(agentId)
            }
        }
    }

    @Provides
    @Singleton
    fun provideAuthRepository(
        centralApi: CentralApi,
        userIdentityStore: UserIdentityStore,
        sessionManager: SessionManager,
        deviceIdentityStore: DeviceIdentityStore,
        secureChannelManager: SecureChannelManager,
    ): AuthRepository {
        return AuthRepository(
            centralApi,
            userIdentityStore,
            sessionManager,
            deviceIdentityStore,
            secureChannelManager,
        )
    }

    @Provides
    @Singleton
    fun provideAgentEventBus(
        webSocketManager: WebSocketManager,
        sessionManager: SessionManager,
    ): AgentEventBus {
        return AgentEventBus(webSocketManager, sessionManager)
    }

    @Provides
    @Singleton
    fun provideOtherAgentChannels(
        webSocketManager: WebSocketManager,
        sessionManager: SessionManager,
        tokenStore: TokenStore,
        agentRepository: AgentRepository,
        deviceIdentityStore: DeviceIdentityStore,
        @Named("otherAgent") client: OkHttpClient,
    ): OtherAgentChannels {
        return OtherAgentChannels(
            authState = sessionManager.authState,
            connectedAgentId = tokenStore::getAgentId,
            sockets = { agentId, token, onStopped ->
                webSocketManager.createOtherAgentEventsConnection(agentId, token, onStopped).asAgentEventsSocket()
            },
            // The agent switch's own mint: a token for this device on that
            // agent, which leaves this device's tokens for other agents valid.
            mintToken = { agentId ->
                agentRepository.getMobileTokensForAgent(
                    agentId,
                    mobileDeviceId = deviceIdentityStore.getOrCreateDeviceId(),
                    mobileDeviceName = deviceIdentityStore.getDeviceName(),
                ).access_token
            },
            http = client,
            // No relay URL yet (signed in, never connected): the central
            // server, as for the user-events socket. An alert's Allow or Deny
            // can reach another computer then.
            relayUrl = { tokenStore.getRelayServerUrl() ?: BuildConfig.CENTRAL_SERVER_URL },
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Default),
        )
    }

    @Provides
    @Singleton
    fun provideSessionRepository(
        restApi: RestApi,
        webSocketManager: WebSocketManager,
        eventBus: AgentEventBus,
        sessionManager: SessionManager,
    ): SessionRepository {
        return SessionRepository(restApi, webSocketManager, eventBus, sessionManager)
    }

    @Provides
    @Singleton
    fun provideAutoScanWsClient(webSocketManager: WebSocketManager): AutoScanWsClient {
        return AutoScanWsClient(webSocketManager)
    }

    @Provides
    @Singleton
    fun provideAutoScanRepository(
        restApi: RestApi,
        eventBus: AgentEventBus,
        autoScanWsClient: AutoScanWsClient,
        sessionManager: SessionManager,
    ): AutoScanRepository {
        return AutoScanRepository(restApi, eventBus, autoScanWsClient, sessionManager)
    }

    @Provides
    @Singleton
    fun provideWorkspacesRepository(
        restApi: RestApi,
        eventBus: AgentEventBus,
        sessionManager: SessionManager,
    ): WorkspacesRepository {
        return WorkspacesRepository(restApi, eventBus, sessionManager)
    }

    @Provides
    @Singleton
    fun provideLinearMetadataRepository(
        restApi: RestApi,
        preferencesStore: PreferencesStore,
    ): LinearMetadataRepository {
        return LinearMetadataRepository(restApi, preferencesStore)
    }

    @Provides
    @Singleton
    fun provideGitRepository(restApi: RestApi, eventBus: AgentEventBus): GitRepository {
        return GitRepository(restApi, eventBus)
    }

    @Provides
    @Singleton
    fun provideVoiceRepository(
        restApi: RestApi,
        eventBus: AgentEventBus,
        sessionManager: SessionManager,
    ): VoiceRepository {
        return VoiceRepository(restApi, eventBus, sessionManager)
    }

    @Provides
    @Singleton
    fun provideAgentSettingsRepository(
        restApi: RestApi,
        eventBus: AgentEventBus,
        sessionManager: SessionManager,
    ): AgentSettingsRepository {
        return AgentSettingsRepository(restApi, eventBus, sessionManager)
    }

    /** The agent-scoped client: the launch route takes the connected agent's mobile token. */
    @Provides
    @Singleton
    fun providePreviewRelayApi(client: OkHttpClient, tokenStore: TokenStore): PreviewRelayApi =
        PreviewRelayApi(client, tokenStore::getRelayServerUrl)

    @Provides
    @Singleton
    fun providePreviewRepository(
        restApi: RestApi,
        relayApi: PreviewRelayApi,
        tokenStore: TokenStore,
        eventBus: AgentEventBus,
        sessionManager: SessionManager,
    ): PreviewRepository = PreviewRepository(restApi, relayApi, tokenStore, eventBus, sessionManager)

    @Provides
    @Singleton
    fun providePathSuggestionRepository(
        restApi: RestApi,
        tokenStore: TokenStore,
    ): PathSuggestionRepository {
        return PathSuggestionRepository(restApi, tokenStore)
    }

    @Provides
    @Singleton
    fun providePreferencesStore(@ApplicationContext context: Context): PreferencesStore {
        return PreferencesStore(context)
    }

    @Provides
    @Singleton
    fun provideTrustKeyPinning(@ApplicationContext context: Context): TrustKeyPinning {
        return TrustKeyPinning(context)
    }

    @Provides
    @Singleton
    fun provideAgentRepository(
        centralApi: CentralApi,
        userIdentityStore: UserIdentityStore,
    ): AgentRepository {
        return AgentRepository(centralApi, userIdentityStore)
    }

    @Provides
    @Singleton
    fun provideDeviceRepository(
        centralApi: CentralApi,
        userIdentityStore: UserIdentityStore,
    ): DeviceRepository {
        return DeviceRepository(centralApi, userIdentityStore)
    }

    @Provides
    @Singleton
    fun provideTemplatesRepository(
        centralApi: CentralApi,
        userIdentityStore: UserIdentityStore,
    ): TemplatesRepository {
        return TemplatesRepository(centralApi, userIdentityStore)
    }

    @Provides
    @Singleton
    fun provideShortcutsRepository(
        centralApi: CentralApi,
        userIdentityStore: UserIdentityStore,
    ): ShortcutsRepository {
        return ShortcutsRepository(centralApi, userIdentityStore)
    }

    @Provides
    @Singleton
    fun provideCustomAgentTypesRepository(
        centralApi: CentralApi,
        userIdentityStore: UserIdentityStore,
    ): CustomAgentTypesRepository {
        return CustomAgentTypesRepository(centralApi, userIdentityStore)
    }

    @Provides
    @Singleton
    fun provideComputerCustomTypesRepository(
        restApi: RestApi,
        customAgentTypesRepository: CustomAgentTypesRepository,
        tokenStore: TokenStore,
        eventBus: AgentEventBus,
        sessionManager: SessionManager,
    ): ComputerCustomTypesRepository = ComputerCustomTypesRepository(
        restApi,
        customAgentTypesRepository,
        tokenStore,
        eventBus,
        sessionManager,
    )

    @Provides
    @Singleton
    fun provideCloudVoiceRepository(
        centralApi: CentralApi,
        userIdentityStore: UserIdentityStore,
    ): CloudVoiceRepository {
        return CloudVoiceRepository(centralApi, userIdentityStore)
    }

    @Provides
    @Singleton
    fun provideUserEventBus(
        webSocketManager: WebSocketManager,
        sessionManager: SessionManager,
        userIdentityStore: UserIdentityStore,
        agentRepository: AgentRepository,
        templatesRepository: TemplatesRepository,
        shortcutsRepository: ShortcutsRepository,
        customAgentTypesRepository: CustomAgentTypesRepository,
        agentPairedConversion: AgentPairedConversion,
        cloudVoiceRepository: CloudVoiceRepository,
        attentionNotifier: AttentionNotifier,
    ): UserEventBus {
        return UserEventBus(
            webSocketManager,
            sessionManager,
            userIdentityStore,
            agentRepository,
            templatesRepository,
            shortcutsRepository,
            customAgentTypesRepository,
            agentPairedConversion,
            cloudVoiceRepository,
            attentionNotifier,
        )
    }

    @Provides
    @Singleton
    fun provideVersionGateRepository(centralApi: CentralApi): VersionGateRepository {
        return VersionGateRepository(centralApi)
    }

    @Provides
    @Singleton
    fun provideAgentVersionMonitor(
        restApi: RestApi,
        tokenStore: TokenStore,
    ): AgentVersionMonitor {
        return AgentVersionMonitor(restApi, tokenStore)
    }

    @Provides
    @Singleton
    fun provideAgentUpdateRepository(restApi: RestApi): AgentUpdateRepository {
        return AgentUpdateRepository(restApi)
    }
}
