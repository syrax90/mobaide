package com.mobaide.app.di

import android.content.Context
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.securechannel.PrefsPendingKeyDeletes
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
    fun provideSecureChannelManager(
        @ApplicationContext context: Context,
        userIdentityStore: UserIdentityStore,
    ): SecureChannelManager = SecureChannelManager(
        openKeyStore = { SecureChannelKeyStore(context) },
        currentUserId = userIdentityStore::getUserId,
        pendingDeletes = PrefsPendingKeyDeletes(context),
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
    ).also { channels ->
        // A changed pin changes the key of the request channel: open it again.
        manager.addPolicyListener { agentId -> channels.close(agentId) }
    }

    @Provides
    @Singleton
    fun provideSecureRequestInterceptor(
        dialer: SecureDialer,
        channels: SecureRequestChannels,
    ): SecureRequestInterceptor = SecureRequestInterceptor(dialer, channels)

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
