package com.mobaide.app.data.securechannel

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import java.util.concurrent.atomic.AtomicBoolean
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

/**
 * Ties the secure channel to the session: the device key of an account is
 * made at its first sign-in after the update and read at each later start,
 * and the request channels close when the agent connection ends.
 */
@Singleton
class SecureChannelLifecycle(
    private val sessionManager: SessionManager,
    private val tokenStore: TokenStore,
    private val manager: SecureChannelManager,
    private val requestChannels: SecureRequestChannels,
    io: CoroutineDispatcher,
) {
    @Inject
    constructor(
        sessionManager: SessionManager,
        tokenStore: TokenStore,
        manager: SecureChannelManager,
        requestChannels: SecureRequestChannels,
    ) : this(sessionManager, tokenStore, manager, requestChannels, Dispatchers.IO)

    /**
     * The secure channel state of the connected computer when no connection
     * to it can work, else null. The screens that show "Reconnecting…" show
     * this state instead.
     */
    val connectedAgentBlock: Flow<AgentSecurityState?> =
        combine(manager.snapshot, sessionManager.authState) { snapshot, _ ->
            tokenStore.getAgentId()?.let { snapshot.stateOf(it, agentProtocolVersion = null) }?.takeIf { it.isBlocking }
        }

    private val scope = CoroutineScope(SupervisorJob() + io)
    private val started = AtomicBoolean()

    fun start() {
        if (!started.compareAndSet(false, true)) return
        scope.launch {
            sessionManager.authState.collect { state ->
                if (state != SessionManager.AuthState.FullyConnected) requestChannels.close()
                if (sessionManager.isUserAuthenticated()) manager.load()
            }
        }
    }
}
