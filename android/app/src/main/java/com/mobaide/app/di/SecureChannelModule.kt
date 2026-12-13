package com.mobaide.app.di

import android.content.Context
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.securechannel.ApprovalRefusal
import com.mobaide.app.data.securechannel.ApprovalRequest
import com.mobaide.app.data.securechannel.DeviceApproval
import com.mobaide.app.data.securechannel.EnrolmentPrompt
import com.mobaide.app.data.securechannel.PrefsPendingKeyDeletes
import com.mobaide.app.data.securechannel.SecureChannelAccountStore
import com.mobaide.app.data.securechannel.SecureDeviceRepository
import com.mobaide.app.data.securechannel.SecureOrders
import com.mobaide.app.data.securechannel.SecureChannelEnrolment
import com.mobaide.app.data.securechannel.SecureChannelKeyStore
import com.mobaide.app.data.securechannel.SecureChannelManager
import com.mobaide.app.data.securechannel.SecureDialer
import com.mobaide.app.data.securechannel.SecureRequestChannels
import com.mobaide.app.data.securechannel.SecureRequestInterceptor
import com.mobaide.app.data.securechannel.SecureSocketOpener
import com.mobaide.app.notifications.AppForegroundTracker
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.android.qualifiers.ApplicationContext
import dagger.hilt.components.SingletonComponent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.map
import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit
import javax.inject.Named
import javax.inject.Singleton

@Module
@InstallIn(SingletonComponent::class)
object SecureChannelModule {

    @Provides
    @Singleton
    fun provideSecureChannelAccountStore(@ApplicationContext context: Context): SecureChannelAccountStore =
        SecureChannelAccountStore(context)

    @Provides
    @Singleton
    fun provideSecureChannelManager(
        @ApplicationContext context: Context,
        userIdentityStore: UserIdentityStore,
        accountState: SecureChannelAccountStore,
    ): SecureChannelManager = SecureChannelManager(
        openKeyStore = { SecureChannelKeyStore(context) },
        currentUserId = userIdentityStore::getUserId,
        pendingDeletes = PrefsPendingKeyDeletes(context),
        accountState = accountState,
    )

    // The app is in front again: each connection checks its 90-second rule at once.
    private fun wakeOf(tracker: AppForegroundTracker): Flow<Unit> =
        tracker.isForeground.filter { it }.map { }

    @Provides
    @Singleton
    fun provideSecureDialer(
        manager: SecureChannelManager,
        deviceIdentityStore: DeviceIdentityStore,
    ): SecureDialer = SecureDialer(manager, deviceIdentityStore)

    /** The timers and the writer of every secure connection run here. */
    @Provides
    @Singleton
    @Named("secureChannel")
    fun provideSecureChannelScope(): CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    @Provides
    @Singleton
    fun provideSecureSocketOpener(
        manager: SecureChannelManager,
        @Named("secureChannel") scope: CoroutineScope,
        appForegroundTracker: AppForegroundTracker,
    ): SecureSocketOpener = SecureSocketOpener(manager, scope, wake = wakeOf(appForegroundTracker))

    /**
     * The client of the `requests` connections. It has no interceptor: the
     * interceptor that answers agent API calls waits for these connections, so
     * they must not pass through it again.
     */
    @Provides
    @Singleton
    @Named("secureChannel")
    fun provideSecureChannelOkHttpClient(): OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .pingInterval(30, TimeUnit.SECONDS)
        .build()

    @Provides
    @Singleton
    fun provideSecureRequestChannels(
        @Named("secureChannel") client: OkHttpClient,
        manager: SecureChannelManager,
        @Named("secureChannel") scope: CoroutineScope,
        appForegroundTracker: AppForegroundTracker,
    ): SecureRequestChannels = SecureRequestChannels(
        sockets = client,
        monitor = manager,
        scope = scope,
        wake = wakeOf(appForegroundTracker),
        keyChanged = { agentId -> agentId in manager.snapshot.value.keyChanged },
        removedDetail = { agentId ->
            val snapshot = manager.snapshot.value
            when {
                // The agent did not read the ticket of this device: it is from before approval tickets.
                agentId in snapshot.approvalTickets -> SecureOrders.UPDATE_COMPUTER_DETAIL
                agentId in snapshot.approvalRefused -> ApprovalRefusal.text(snapshot.approvalRefused.getValue(agentId))
                agentId in snapshot.approvalPending -> SecureRequestChannels.APPROVAL_PENDING_DETAIL
                else -> SecureRequestChannels.DEVICE_REMOVED_DETAIL
            }
        },
    ).also { channels ->
        // A changed pin changes the key of the request channel: open it again.
        manager.addPolicyListener { agentId -> channels.close(agentId) }
    }

    @Provides
    @Singleton
    fun provideSecureRequestInterceptor(
        dialer: SecureDialer,
        channels: SecureRequestChannels,
        manager: SecureChannelManager,
    ): SecureRequestInterceptor = SecureRequestInterceptor(
        dialer = dialer,
        channels = channels,
        strictMode = manager,
    )

    /** Started by the activity: the queue then follows the request channels and the agent list. */
    @Provides
    @Singleton
    fun provideSecureOrders(
        channels: SecureRequestChannels,
        dialer: SecureDialer,
        manager: SecureChannelManager,
        agentRepository: AgentRepository,
        deviceIdentityStore: DeviceIdentityStore,
        accountState: SecureChannelAccountStore,
        userIdentityStore: UserIdentityStore,
        @Named("secureChannel") scope: CoroutineScope,
    ): SecureOrders = SecureOrders(
        channels = channels,
        dialer = dialer,
        manager = manager,
        agentRepository = agentRepository,
        deviceIdentityStore = deviceIdentityStore,
        store = accountState,
        currentUserId = userIdentityStore::getUserId,
        scope = scope,
    )

    @Provides
    @Singleton
    fun provideSecureDeviceRepository(
        orders: SecureOrders,
        agentEventBus: AgentEventBus,
        tokenStore: TokenStore,
        @Named("secureChannel") scope: CoroutineScope,
    ): SecureDeviceRepository = SecureDeviceRepository(orders, agentEventBus, tokenStore::getAgentId, scope)

    @Provides
    @Singleton
    fun provideDeviceApproval(
        manager: SecureChannelManager,
        orders: SecureOrders,
        agentRepository: AgentRepository,
        centralApi: CentralApi,
        userIdentityStore: UserIdentityStore,
        deviceIdentityStore: DeviceIdentityStore,
    ): DeviceApproval =
        DeviceApproval(manager, orders, agentRepository, centralApi, userIdentityStore, deviceIdentityStore)

    @Provides
    @Singleton
    fun provideApprovalRequest(
        manager: SecureChannelManager,
        centralApi: CentralApi,
        userIdentityStore: UserIdentityStore,
        deviceIdentityStore: DeviceIdentityStore,
        agentRepository: AgentRepository,
        @Named("secureChannel") scope: CoroutineScope,
    ): ApprovalRequest =
        ApprovalRequest(manager, centralApi, userIdentityStore, deviceIdentityStore, agentRepository, scope)

    @Provides
    @Singleton
    fun provideEnrolmentPrompt(
        manager: SecureChannelManager,
        agentRepository: AgentRepository,
        accountState: SecureChannelAccountStore,
        userIdentityStore: UserIdentityStore,
    ): EnrolmentPrompt = EnrolmentPrompt(manager, agentRepository, accountState, userIdentityStore::getUserId)

    @Provides
    @Singleton
    fun provideSecureChannelEnrolment(
        agentRepository: AgentRepository,
        deviceIdentityStore: DeviceIdentityStore,
        manager: SecureChannelManager,
        dialer: SecureDialer,
        channels: SecureRequestChannels,
    ): SecureChannelEnrolment =
        SecureChannelEnrolment(agentRepository, deviceIdentityStore, manager, dialer, channels)
}
