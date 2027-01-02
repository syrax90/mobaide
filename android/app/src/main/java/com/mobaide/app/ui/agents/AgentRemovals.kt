package com.mobaide.app.ui.agents

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.securechannel.SecureOrderPaths
import com.mobaide.app.data.securechannel.SecureOrders
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.launch
import javax.inject.Inject
import javax.inject.Singleton

/**
 * The question before [agentId] is removed from the account. [canUninstall]:
 * this device can order the computer to uninstall Mobaide first.
 */
data class AgentRemovalState(
    val agentId: String,
    val agentName: String,
    val canUninstall: Boolean,
    /** The computer has not answered the uninstall order yet, or the account removal runs. */
    val working: Boolean = false,
    /** Why the uninstall order did not work: nothing was removed. */
    val error: String? = null,
)

/**
 * The question as the dialog shows it now: a computer that went offline takes
 * no order, so the dialog offers the account removal alone. A removal that
 * runs keeps what was asked.
 */
internal fun AgentRemovalState.against(agents: List<AgentSummaryResponse>): AgentRemovalState =
    if (working || agents.any { it.agent_id == agentId && it.online }) this else copy(canUninstall = false)

/** The text that the agent list shows when a removal ended. */
data class AgentRemovalResult(val text: String, val failed: Boolean)

/**
 * Removes computers from the account, for the agent list.
 *
 * Runs on its own app-scoped [scope], never a ViewModel's: the removal of the
 * connected computer resets the back stack, which destroys the screen that
 * asked for it. A computer that took the uninstall order must still leave the
 * account, and the next agent list tells the result.
 */
@Singleton
class AgentRemovals @Inject constructor(
    private val agentRepository: AgentRepository,
    private val tokenStore: TokenStore,
    private val sessionManager: SessionManager,
    private val agentEventBus: AgentEventBus,
    private val secureOrders: SecureOrders,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    private val _state = MutableStateFlow<AgentRemovalState?>(null)
    val state: StateFlow<AgentRemovalState?> = _state.asStateFlow()

    private val _results = Channel<AgentRemovalResult>(Channel.BUFFERED)
    val results: Flow<AgentRemovalResult> = _results.receiveAsFlow()

    fun ask(agentId: String, agentName: String, canUninstall: Boolean) {
        if (_state.value?.working == true) return
        _state.value = AgentRemovalState(agentId, agentName, canUninstall)
    }

    fun dismiss() {
        if (_state.value?.working != true) _state.value = null
    }

    /**
     * Removes the agent of the question from the account. With [uninstall] the
     * computer gets the order to uninstall Mobaide first, on its secure
     * channel: when it does not take the order, nothing is removed. An end
     * after a sign-out shows nothing: it would wait for the next account.
     */
    fun confirm(uninstall: Boolean) {
        val asked = _state.value?.takeIf { !it.working } ?: return
        val ordersUninstall = uninstall && asked.canUninstall
        _state.value = asked.copy(canUninstall = ordersUninstall, working = true, error = null)
        scope.launch {
            if (ordersUninstall) {
                val answer = secureOrders.call(asked.agentId, "POST", SecureOrderPaths.UNINSTALL)
                if (answer.status != 200) {
                    val refused = asked.copy(error = AgentRemovalCopy.uninstallFailed(asked.agentName, answer))
                    _state.value = refused.takeIf { sessionManager.isUserAuthenticated() }
                    return@launch
                }
            }
            val result = removeFromAccount(asked, ordersUninstall)
            _state.value = null
            if (result != null && sessionManager.isUserAuthenticated()) _results.send(result)
        }
    }

    private suspend fun removeFromAccount(asked: AgentRemovalState, uninstalling: Boolean): AgentRemovalResult? =
        try {
            if (asked.agentId == tokenStore.getAgentId()) {
                agentEventBus.stop()
                sessionManager.agentDisconnect()
            }
            agentRepository.deleteAgent(asked.agentId)
            if (uninstalling) AgentRemovalResult(AgentRemovalCopy.uninstalling(asked.agentName), failed = false) else null
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            val text = if (uninstalling) {
                AgentRemovalCopy.stillInAccount(asked.agentName)
            } else {
                e.message ?: "Failed to remove agent"
            }
            AgentRemovalResult(text, failed = true)
        }
}
