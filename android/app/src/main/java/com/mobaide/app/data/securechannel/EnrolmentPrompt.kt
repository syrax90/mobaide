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

/** A computer that the prompt "Encrypt this device" names. */
data class PromptComputer(val agentId: String, val name: String)

/**
 * The computers that the prompt "Encrypt this device" names ("Secure channel
 * client rules" in PROTOCOL.md): not enrolled, no ticket and no approval on
 * the way, and a known version that has the secure channel. Each
 * is named once per sign-in; the asked set is deleted with the keys.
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
            // A computer that never told its version cannot take a device yet: it is named when it does.
            if (agent.agent_protocol_version == null) return@mapNotNull null
            val state = snapshot.stateOf(agentId, agent.agent_protocol_version, agent.online)
            if (state == AgentSecurityState.NotEnrolled) PromptComputer(agentId, agent.name) else null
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
