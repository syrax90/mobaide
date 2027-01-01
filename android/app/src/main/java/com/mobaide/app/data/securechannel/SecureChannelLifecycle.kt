package com.mobaide.app.data.securechannel

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.AgentSummaryResponse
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
 * the request channels close when the agent connection ends, and the strict
 * mode hints of the agent list reach the gate of the plaintext paths.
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
                // Online as the notice reads it, so the two agree on an offline
                // computer whose key changed.
                val online = agents.firstOrNull { it.agent_id == agentId }?.online ?: true
                snapshot.stateOf(agentId, agentProtocolVersion = null, online = online)
            }?.takeIf { it.isBlocking }
        }

    private val scope = CoroutineScope(SupervisorJob() + io)
    private val started = AtomicBoolean()

    fun start() {
        if (!started.compareAndSet(false, true)) return
        manager.attachAgentListReads()
        scope.launch {
            sessionManager.authState.collect { state ->
                if (state != SessionManager.AuthState.FullyConnected) requestChannels.close()
                if (sessionManager.isUserAuthenticated()) manager.load() else manager.signedOut()
            }
        }
        scope.launch {
            agentRepository.observeAgents().collect { agents -> manager.setStrictModeHints(agents.strictAgentIds()) }
        }
        scope.launch {
            agentRepository.observeListReads().collect { userId ->
                manager.agentListRead(userId, agentRepository.observeAgents().value.strictAgentIds())
            }
        }
    }

    private fun List<AgentSummaryResponse>.strictAgentIds(): Set<String> =
        filter { it.strict_mode }.mapTo(HashSet()) { it.agent_id }
}
