package com.mobaide.app.ui.sessions.panel

import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.OtherAgentChannels
import com.mobaide.app.data.repository.WorkspacesRepository
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import javax.inject.Inject
import javax.inject.Singleton

/**
 * The workspace orders the sessions tree is saving, for the sessions panel and
 * the Sessions screen alike. Saves run one at a time, in drop order. While one
 * runs, its agent's tree shows its order, so neither the old list nor its echo
 * snaps the rows back.
 */
@Singleton
class WorkspaceOrderSaves @Inject constructor(
    private val workspacesRepository: WorkspacesRepository,
    private val otherAgentChannels: OtherAgentChannels,
    private val tokenStore: TokenStore,
) {
    private val _overrides = MutableStateFlow<Map<String, List<String>>>(emptyMap())

    /** The order each agent's tree shows while its save runs, by agent ID. */
    val overrides: StateFlow<Map<String, List<String>>> = _overrides.asStateFlow()

    private val lock = Mutex()

    /**
     * Shows [names] in [agentId]'s tree at once, then saves them as that
     * agent's whole workspace order after the saves before it. A save that a
     * later drop on the same agent replaced is skipped, and its failure is not
     * thrown. Finishes even when the caller's scope ends.
     */
    suspend fun save(agentId: String, names: List<String>) {
        _overrides.update { it + (agentId to names) }
        fun latest() = _overrides.value[agentId] === names
        try {
            withContext(NonCancellable) {
                lock.withLock { if (latest()) write(agentId, names) }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            if (latest()) throw e
        } finally {
            _overrides.update { if (it[agentId] === names) it - agentId else it }
        }
    }

    // The connected agent is read when the save runs, not when it was dropped:
    // after a switch while it waited, the connected agent's API reaches
    // another computer. Both calls put the answer into the agent's list.
    private suspend fun write(agentId: String, names: List<String>) {
        if (agentId == tokenStore.getAgentId()) {
            workspacesRepository.reorderWorkspaces(names)
        } else {
            otherAgentChannels.reorderWorkspaces(agentId, names)
        }
    }
}
