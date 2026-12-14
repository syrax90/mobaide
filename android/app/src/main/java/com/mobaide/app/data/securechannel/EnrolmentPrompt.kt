package com.mobaide.app.data.securechannel

import com.mobaide.app.data.repository.AgentRepository
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.withContext

/** A computer that the prompt "Encrypt this device" names. [strict]: it refuses this device. */
data class PromptComputer(val agentId: String, val name: String, val strict: Boolean)

/**
 * The computers that the prompt "Encrypt this device" names ("Secure channel
 * client rules" in PROTOCOL.md): no pin under any account, no ticket and no
 * approval on the way, and able to use the secure channel or in strict mode.
 * Each is named once per sign-in; the asked set is deleted with the keys.
 */
class EnrolmentPrompt(
    private val manager: SecureChannelManager,
    agentRepository: AgentRepository,
    private val store: SecureChannelAccountStore,
    private val currentUserId: () -> String?,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) {
    // The account whose asked set could not be written: no prompt for it until the app starts again.
    private val writeFailedFor = MutableStateFlow<String?>(null)

    val candidates: Flow<List<PromptComputer>> = combine(
        manager.snapshot,
        agentRepository.observeAgents(),
        store.changes,
        writeFailedFor,
    ) { snapshot, agents, _, failedFor ->
        val userId = currentUserId()?.takeIf(::isValidUserId)
        if (userId == null || userId == failedFor || !snapshot.ready || snapshot.keysUnreadable) {
            return@combine emptyList()
        }
        val asked = try {
            store.askedAgents(userId)
        } catch (e: Exception) {
            null
        } ?: return@combine emptyList()
        agents.distinctBy { it.agent_id }.mapNotNull { agent ->
            val agentId = agent.agent_id
            if (agentId in asked || agentId in snapshot.approvalTickets || agentId in snapshot.approvalPending) {
                return@mapNotNull null
            }
            val state = snapshot.stateOf(agentId, agent.agent_protocol_version, agent.online)
            // The hint of the snapshot comes from this list: the entry says strict mode also before it arrives.
            val noPin = state == AgentSecurityState.NotEncrypted || state == AgentSecurityState.UpdateComputer
            when {
                state == AgentSecurityState.StrictMode || (noPin && agent.strict_mode) ->
                    PromptComputer(agentId, agent.name, strict = true)
                state == AgentSecurityState.NotEncrypted -> PromptComputer(agentId, agent.name, strict = false)
                else -> null
            }
        }
    }.flowOn(io).distinctUntilChanged()

    /** Every way out of the prompt names its computers as asked. */
    suspend fun markAsked(agentIds: Collection<String>) = withContext(io) {
        val userId = currentUserId()?.takeIf(::isValidUserId) ?: return@withContext
        try {
            store.addAskedAgents(userId, agentIds)
        } catch (e: Exception) {
            writeFailedFor.value = userId
        }
    }
}
