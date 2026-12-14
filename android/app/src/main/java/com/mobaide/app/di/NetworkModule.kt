package com.mobaide.app.di

import com.mobaide.app.BuildConfig
import com.mobaide.app.data.auth.AuthInterceptor
import com.mobaide.app.data.auth.CentralAuthInterceptor
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.securechannel.SecureRequestInterceptor
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent
import okhttp3.OkHttpClient
import java.util.concurrent.TimeUnit
import javax.inject.Named
import javax.inject.Singleton

@Module
@InstallIn(SingletonComponent::class)
object NetworkModule {

    /**
     * Provide the bare OkHttpClient used by
     * [com.mobaide.app.data.auth.SessionManager] to issue
     * `/api/auth/refresh` calls. Must NOT include [AuthInterceptor]:
     * routing refresh traffic back through the interceptor that depends
     * on SessionManager would create a Hilt cycle and a runtime
     * re-entrance loop.
     */
    @Provides
    @Singleton
    @Named("refresh")
    fun provideRefreshOkHttpClient(): OkHttpClient {
        return OkHttpClient.Builder()
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .build()
    }

    @Provides
    @Singleton
    fun provideOkHttpClient(
        authInterceptor: AuthInterceptor,
        secureRequestInterceptor: SecureRequestInterceptor,
    ): OkHttpClient {
        return OkHttpClient.Builder()
            .addInterceptor(authInterceptor)
            // After the token: it answers the agent API calls of a pinned
            // agent from the request channel, with the token of the call.
            .addInterceptor(secureRequestInterceptor)
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .pingInterval(30, TimeUnit.SECONDS)
            .build()
    }

    /**
     * Client for the agent API calls the sessions panel makes to an agent
     * other than the connected one (stopping one of its sessions). The caller
     * sets that agent's own token: [AuthInterceptor] would add the connected
     * agent's token, which the relay refuses for any other agent, and its
     * 401 handling would refresh the wrong credentials. The secure-channel
     * interceptor still decides the route for that agent.
     */
    @Provides
    @Singleton
    @Named("otherAgent")
    fun provideOtherAgentOkHttpClient(
        secureRequestInterceptor: SecureRequestInterceptor,
    ): OkHttpClient {
        return OkHttpClient.Builder()
            .addInterceptor(secureRequestInterceptor)
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .build()
    }

    /**
     * Provide the OkHttpClient for [CentralApi] user-scoped central-server
     * REST endpoints (user auth + agent CRUD + mobile-token issuance).
     * Carries [CentralAuthInterceptor] so that a 401 on any authenticated
     * endpoint atomically invalidates the local session — the dashboard
     * JWT has no refresh token, so a server rejection is terminal and the
     * user must re-login.
     */
    @Provides
    @Singleton
    @Named("central")
    fun provideCentralOkHttpClient(
        centralAuthInterceptor: CentralAuthInterceptor,
    ): OkHttpClient {
        return OkHttpClient.Builder()
            .addInterceptor(centralAuthInterceptor)
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .build()
    }

    @Provides
    @Singleton
    fun provideCentralApi(@Named("central") client: OkHttpClient): CentralApi {
        return CentralApi(client, BuildConfig.CENTRAL_SERVER_URL)
    }

    /**
     * Client for user-scoped WebSockets (`ws/user-events`), which carry the
     * dashboard JWT in their query string. It must not share the agent-scoped
     * client above: [AuthInterceptor] synthesises a local 401 for every
     * request made before an agent is connected, and the socket treats a 401
     * upgrade as "token rejected" and signs the user out — so the channel,
     * which now opens right after sign-in, would log every user straight back
     * out. [CentralAuthInterceptor] only reacts to a real 401 from the relay,
     * and the ping keeps a dead peer from stalling presence updates.
     */
    @Provides
    @Singleton
    @Named("user")
    fun provideUserOkHttpClient(
        centralAuthInterceptor: CentralAuthInterceptor,
    ): OkHttpClient {
        return OkHttpClient.Builder()
            .addInterceptor(centralAuthInterceptor)
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .pingInterval(30, TimeUnit.SECONDS)
            .build()
    }
}
