package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.AgentEvent
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.data.network.dto.CustomAgentTypeImportItem
import com.mobaide.app.data.network.dto.CustomAgentTypeImportRequest
import com.mobaide.app.data.network.dto.CustomAgentTypeImportResponse
import com.mobaide.app.data.network.dto.CustomAgentTypesResponse
import com.mobaide.app.data.network.dto.UpdateCustomAgentTypeRequest
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

/**
 * The custom agent types that the connected computer keeps itself
 * (`capabilities.custom_agent_types.local`), fed by the whole-list
 * `custom_agent_types.changed` event into [CustomAgentTypesRepository].
 * Leaving the connected state (sign-out, agent switch) clears the list.
 */
class ComputerCustomTypesRepository(
    private val restApi: RestApi,
    private val customTypes: CustomAgentTypesRepository,
    private val tokenStore: TokenStore,
    eventBus: AgentEventBus,
    sessionManager: SessionManager,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    /** Bumped by every `custom_agent_types.changed`, so an older REST answer never overwrites it. */
    private val events = AtomicLong()

    /** Computers whose import was offered in this app run, so the offer comes at most once. */
    private val importOffered = ConcurrentHashMap.newKeySet<String>()

    /** The list of the connected computer, or null while it uses the account list. */
    val state: StateFlow<ComputerCustomTypes?> = customTypes.observeComputerTypes()

    val accountTypes: StateFlow<List<CustomAgentTypeDto>> = customTypes.observeAccountTypes()

    init {
        scope.launch {
            eventBus.stream<AgentEvent.CustomAgentTypesChanged>().collect { event ->
                events.incrementAndGet()
                val agentId = tokenStore.getAgentId() ?: return@collect
                customTypes.setComputerTypes(event.list.toState(agentId))
            }
        }
        scope.launch {
            // A quick agent switch can skip the states between two connections,
            // so a list of another agent is dropped as well.
            sessionManager.authState.collect { auth ->
                val agentId = state.value?.agentId
                if (auth != SessionManager.AuthState.FullyConnected || (agentId != null && agentId != tokenStore.getAgentId())) {
                    customTypes.setComputerTypes(null)
                }
            }
        }
    }

    /** Reads the list of the connected computer. An event that arrived in the meantime is newer and wins. */
    suspend fun refresh() {
        val agentId = tokenStore.getAgentId() ?: return
        val before = events.get()
        val answer = restApi.listCustomAgentTypes()
        applyIfCurrent(agentId, before) { answer.toState(agentId) }
    }

    suspend fun create(name: String, command: String): CustomAgentTypeDto {
        val agentId = tokenStore.getAgentId()
        val before = events.get()
        val created = restApi.createCustomAgentType(name, command)
        applyIfCurrent(agentId, before) { it?.copy(types = it.types.upsert(created)) }
        return created
    }

    suspend fun update(typeId: String, name: String, command: String): CustomAgentTypeDto {
        val agentId = tokenStore.getAgentId()
        val before = events.get()
        val updated = restApi.updateCustomAgentType(typeId, UpdateCustomAgentTypeRequest(name = name, command = command))
        applyIfCurrent(agentId, before) { it?.copy(types = it.types.upsert(updated)) }
        return updated
    }

    /** Deletes the type on this computer only. Saved shortcuts of its kind stay: another computer can have the same ID. */
    suspend fun delete(typeId: String) {
        val agentId = tokenStore.getAgentId()
        val before = events.get()
        restApi.deleteCustomAgentType(typeId)
        applyIfCurrent(agentId, before) { it?.copy(types = it.types.filterNot { type -> type.id == typeId }) }
    }

    /** Copies [types] of the account list to the computer. An empty list skips the import. */
    suspend fun import(types: List<CustomAgentTypeDto>): CustomAgentTypeImportResponse {
        val agentId = tokenStore.getAgentId()
        val before = events.get()
        val answer = restApi.importCustomAgentTypes(
            CustomAgentTypeImportRequest(types.map { CustomAgentTypeImportItem(it.id, it.name, it.command) }),
        )
        if (agentId != null) {
            applyIfCurrent(agentId, before) { ComputerCustomTypes(agentId, answer.types, answer.import_done) }
        }
        return answer
    }

    /** True the first time it is asked for [agentId] in this app run. */
    fun claimImportOffer(agentId: String): Boolean = importOffered.add(agentId)

    private inline fun applyIfCurrent(
        agentId: String?,
        before: Long,
        next: (ComputerCustomTypes?) -> ComputerCustomTypes?,
    ) {
        if (agentId == null || tokenStore.getAgentId() != agentId || events.get() != before) return
        val current = state.value?.takeIf { it.agentId == agentId }
        next(current)?.let(customTypes::setComputerTypes)
    }

    private fun CustomAgentTypesResponse.toState(agentId: String) = ComputerCustomTypes(agentId, types, import_done)

    private fun List<CustomAgentTypeDto>.upsert(type: CustomAgentTypeDto): List<CustomAgentTypeDto> {
        val index = indexOfFirst { it.id == type.id }
        return if (index < 0) this + type else toMutableList().also { it[index] = type }
    }
}
