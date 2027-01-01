package com.mobaide.app.data.securechannel

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.repository.AgentRepository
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
    private val agentRepository: AgentRepository,
    io: CoroutineDispatcher,
) {
    @Inject
    constructor(
        sessionManager: SessionManager,
        tokenStore: TokenStore,
        manager: SecureChannelManager,
        requestChannels: SecureRequestChannels,
        agentRepository: AgentRepository,
    ) : this(sessionManager, tokenStore, manager, requestChannels, agentRepository, Dispatchers.IO)

    /**
     * The secure channel state of the connected computer when no connection
     * to it can work, else null. The screens that show "Reconnecting…" show
     * this state instead.
     */
    val connectedAgentBlock: Flow<AgentSecurityState?> =
        combine(
            manager.snapshot,
            sessionManager.authState,
            agentRepository.observeAgents(),
        ) { snapshot, _, agents ->
            tokenStore.getAgentId()?.let { agentId ->
                if (!snapshot.ready) return@let null
                // The hints as the notice reads them, so the two agree on an
                // offline computer whose key changed and on one that is too old.
                val agent = agents.firstOrNull { it.agent_id == agentId }
                snapshot.stateOf(agentId, agent?.agent_protocol_version, online = agent?.online ?: true)
            }?.takeIf { it.isBlocking }
        }

    private val scope = CoroutineScope(SupervisorJob() + io)
    private val started = AtomicBoolean()

    fun start() {
        if (!started.compareAndSet(false, true)) return
        scope.launch {
            sessionManager.authState.collect { state ->
                if (state != SessionManager.AuthState.FullyConnected) requestChannels.close()
                if (sessionManager.isUserAuthenticated()) manager.load() else manager.signedOut()
            }
        }
    }
}
