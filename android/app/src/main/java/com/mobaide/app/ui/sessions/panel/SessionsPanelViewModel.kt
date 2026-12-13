package com.mobaide.app.ui.sessions.panel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.AgentChannelHold
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.events.OtherAgentChannels
import com.mobaide.app.data.events.OtherAgentState
import com.mobaide.app.data.local.SessionsPanelFolds
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AgentSwitchCoordinator
import com.mobaide.app.data.repository.CustomAgentTypesRepository
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.data.repository.SwitchDestination
import com.mobaide.app.data.repository.WorkspacesRepository
import com.mobaide.app.data.securechannel.SecureChannelManager
import com.mobaide.app.data.securechannel.SecureChannelSnapshot
import com.mobaide.app.data.securechannel.isValidSessionId
import com.mobaide.app.data.securechannel.stateOf
import com.mobaide.app.ui.securechannel.SecureChannelCopy
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import javax.inject.Inject

/** One agent of the panel's tree. */
data class PanelAgentNode(
    val agentId: String,
    val name: String,
    val online: Boolean,
    /** The agent the app is connected to: the agent of the session on screen. */
    val current: Boolean,
    /** False until the agent pushed its list over a live channel; the node
     *  shows a note instead of an empty list meanwhile. */
    val synced: Boolean,
    /** Why another agent's list cannot load (its secure channel), in place of "Connecting…". */
    val blockMessage: String? = null,
    val sessions: List<SessionResponse> = emptyList(),
    val groups: List<SessionGroup> = emptyList(),
    /** In the account's list, so its place can be saved; false for the stand-in of the connected agent. */
    val listed: Boolean = true,
) {
    /** The connected agent keeps its node while offline: its list is what the screen was opened from. */
    val expandable: Boolean get() = current || online
}

data class SessionsPanelUiState(
    /** The account's agents in its list order; the connected agent leads when the list lacks it. */
    val agents: List<PanelAgentNode> = emptyList(),
    val customTypeNames: Map<String, String> = emptyMap(),
    /** The agent a switch is in flight for, or null; the panel starts no other one meanwhile. */
    val switchingAgentId: String? = null,
    /** The session a panel-started stop is waiting on, if any; every row's
     *  stop control is disabled while it is set. */
    val stoppingSessionId: String? = null,
    /**
     * The tree nodes flipped from how they start: an agent ID or
     * `<agentId>/<group key>` is folded when listed; `<agentId>/idle`
     * ("Other workspaces") starts folded, so listed means open.
     */
    val collapsed: Set<String> = emptySet(),
    /** The user is dragging the agents and workspaces into a new order. */
    val reordering: Boolean = false,
    /** Why the last reorder did not save; it shows in the reorder view. */
    val reorderError: String? = null,
) {
    /**
     * The lists the reorder view offers, each only reordered inside itself:
     * the online agents, the offline agents, then each online agent's
     * workspaces that hold a session. A list with fewer than two rows is left out.
     */
    val reorderSections: List<ReorderSection> by lazy { reorderSectionsOf(agents) }

    /** The reorder view is up: asked for, with something to reorder. */
    val showReorder: Boolean get() = reordering && reorderSections.isNotEmpty()

    val connectedAgent: PanelAgentNode?
        get() = agents.firstOrNull { it.current }

    /** The connected agent's live list. */
    val sessions: List<SessionResponse>
        get() = connectedAgent?.sessions.orEmpty()

    fun sessionsOf(agentId: String): List<SessionResponse> =
        agents.firstOrNull { it.agentId == agentId }?.sessions.orEmpty()
}

const val ONLINE_AGENTS_SECTION = "agents:online"
const val OFFLINE_AGENTS_SECTION = "agents:offline"
private const val WORKSPACES_SECTION_PREFIX = "workspaces:"

fun workspacesSectionKey(agentId: String) = WORKSPACES_SECTION_PREFIX + agentId

const val REORDER_FAILED = "Reorder failed — reverted."

private fun reorderSectionsOf(agents: List<PanelAgentNode>): List<ReorderSection> = buildList {
    val listed = agents.filter { it.listed }
    fun agentSection(key: String, title: String, nodes: List<PanelAgentNode>) {
        if (nodes.size < 2) return
        add(ReorderSection(key, title, nodes.map { ReorderEntry(it.agentId, it.name, online = it.online) }))
    }
    agentSection(ONLINE_AGENTS_SECTION, "Online agents", listed.filter { it.online })
    agentSection(OFFLINE_AGENTS_SECTION, "Offline agents", listed.filter { !it.online })
    for (node in agents) {
        if (!node.online || !node.synced) continue
        val names = reorderableWorkspaces(splitIdleWorkspaces(node.groups).active)
        if (names.size < 2) continue
        add(ReorderSection(workspacesSectionKey(node.agentId), "Workspaces on ${node.name}", names.map { ReorderEntry(it, it) }))
    }
}

/** A row whose stop the user is confirming, with the agent it runs on. */
data class PanelStopTarget(val agentId: String, val session: SessionResponse)

sealed interface SessionsPanelEvent {
    /** [nextSessionId] is the open session to show instead when the stopped
     *  one is on screen, or null when none is left. */
    data class Stopped(val sessionId: String, val nextSessionId: String?) : SessionsPanelEvent
    data class StopFailed(val message: String) : SessionsPanelEvent

    /** A session or the create wizard on another agent could not be opened. */
    data class SwitchFailed(val message: String) : SessionsPanelEvent
}

/**
 * State for the session screens' sessions drawer: a tree of the account's
 * agents, each with its sessions grouped by workspace. The connected agent's
 * lists are its bus-fed repository caches. Every other online agent's lists
 * come from its own events channel, held through [OtherAgentChannels] while
 * the drawer is open.
 */
@HiltViewModel
class SessionsPanelViewModel @Inject constructor(
    private val sessionRepository: SessionRepository,
    private val workspacesRepository: WorkspacesRepository,
    customAgentTypesRepository: CustomAgentTypesRepository,
    private val agentRepository: AgentRepository,
    tokenStore: TokenStore,
    agentEventBus: AgentEventBus,
    private val agentSwitchCoordinator: AgentSwitchCoordinator,
    private val otherAgentChannels: OtherAgentChannels,
    secureChannelManager: SecureChannelManager,
    private val folds: SessionsPanelFolds,
    private val workspaceOrderSaves: WorkspaceOrderSaves,
) : ViewModel() {

    private val connectedAgentId = tokenStore.getAgentId()

    private val stoppingSessionId = MutableStateFlow<String?>(null)

    // Set while the panel refreshes the agent list ahead of a switch: the
    // coordinator marks its own switch only once it starts.
    private val pendingSwitchAgentId = MutableStateFlow<String?>(null)

    private val panelOpen = MutableStateFlow(false)
    private val holds = HashMap<String, AgentChannelHold>()

    private val reordering = MutableStateFlow(false)
    private val reorderError = MutableStateFlow<String?>(null)

    private val _events = Channel<SessionsPanelEvent>(Channel.BUFFERED)
    val events: Flow<SessionsPanelEvent> = _events.receiveAsFlow()

    // A snapshot from a dropped tunnel is not agent-authoritative (see
    // `SessionRepository`), so the list reads as synced only while the bus is up.
    private fun isSynced(synced: Boolean, connection: AgentEventBus.ConnState) =
        synced && connection == AgentEventBus.ConnState.Connected

    private class ConnectedLists(
        val sessions: List<SessionResponse>,
        val synced: Boolean,
        val workspaces: List<WorkspaceInfo>,
    )

    private val connectedLists = combine(
        sessionRepository.observeSessionList(),
        sessionRepository.observeSessionsSynced(),
        agentEventBus.connection,
        workspacesRepository.observeWorkspaces(),
    ) { sessions, synced, connection, workspaces ->
        ConnectedLists(sessions, isSynced(synced, connection), workspaces)
    }

    /** The agent's own workspace order, as the create wizard shows it, or the order a save is writing. */
    private fun orderedWorkspaces(workspaces: List<WorkspaceInfo>, override: List<String>?): List<WorkspaceInfo> {
        val sorted = workspaces.sortedBy { it.order }
        return if (override == null) sorted else rankedBy(sorted, override) { it.name }
    }

    private fun node(
        agentId: String,
        agent: AgentSummaryResponse?,
        current: Boolean,
        online: Boolean,
        synced: Boolean,
        blockMessage: String?,
        sessions: List<SessionResponse>,
        workspaces: List<WorkspaceInfo>,
        override: List<String>?,
    ) = PanelAgentNode(
        agentId = agentId,
        name = agent?.name ?: "Connected agent",
        online = online,
        current = current,
        synced = synced,
        blockMessage = blockMessage,
        sessions = sessions,
        groups = if (synced) groupSessionsByWorkspace(sessions, orderedWorkspaces(workspaces, override)) else emptyList(),
        listed = agent != null,
    )

    private fun nodes(
        connected: ConnectedLists,
        agents: List<AgentSummaryResponse>,
        others: Map<String, OtherAgentState>,
        security: SecureChannelSnapshot,
        overrides: Map<String, List<String>>,
    ): List<PanelAgentNode> {
        // Online agents first, each part in the user's order (the server's list order).
        val listed = agents.sortedBy { !it.online }.map { agent ->
            if (agent.agent_id == connectedAgentId) {
                node(
                    agent.agent_id, agent, current = true, online = agent.online, synced = connected.synced,
                    blockMessage = null, sessions = connected.sessions, workspaces = connected.workspaces,
                    override = overrides[agent.agent_id],
                )
            } else {
                val lists = others[agent.agent_id]?.takeIf { agent.online }
                // The same words the agent list and the "no connection" chips show.
                val block = security.stateOf(agent.agent_id, agent.agent_protocol_version, agent.online)
                    .takeIf { it.isBlocking }
                    ?.let(SecureChannelCopy::line)
                node(
                    agent.agent_id, agent, current = false, online = agent.online,
                    synced = lists?.synced == true, blockMessage = block,
                    sessions = lists?.sessions.orEmpty(), workspaces = lists?.workspaces.orEmpty(),
                    override = overrides[agent.agent_id],
                )
            }
        }
        val connectedId = connectedAgentId ?: return listed
        if (listed.any { it.current }) return listed
        // The agent on screen is listed even before the account's list arrives.
        return listOf(
            node(
                connectedId, null, current = true, online = true, synced = connected.synced,
                blockMessage = null, sessions = connected.sessions, workspaces = connected.workspaces,
                override = overrides[connectedId],
            ),
        ) + listed
    }

    private val agentNodes = combine(
        connectedLists,
        agentRepository.observeAgents(),
        otherAgentChannels.states,
        secureChannelManager.snapshot,
        workspaceOrderSaves.overrides,
        ::nodes,
    )

    private fun panelState(
        agents: List<PanelAgentNode>,
        types: List<CustomAgentTypeDto>,
        switching: String?,
        stopping: String?,
        collapsed: List<String>,
        reorder: ReorderFlags = ReorderFlags(),
    ) = SessionsPanelUiState(
        agents = agents,
        customTypeNames = types.associate { "custom_${it.id}" to it.name },
        switchingAgentId = switching,
        stoppingSessionId = stopping,
        collapsed = collapsed.toSet(),
        reordering = reorder.reordering,
        reorderError = reorder.error,
    )

    private data class ReorderFlags(val reordering: Boolean = false, val error: String? = null)

    // Seeded from the caches rather than empty: a terminal that opens with the
    // drawer already up (a stop hand-off) must not flash "Reconnecting…" or
    // fade every row in on its first frame.
    val uiState: StateFlow<SessionsPanelUiState> = combine(
        agentNodes,
        customAgentTypesRepository.observeTypes(),
        combine(pendingSwitchAgentId, agentSwitchCoordinator.switchingAgentId) { pending, switching ->
            pending ?: switching
        },
        combine(stoppingSessionId, folds.collapsed, reordering, reorderError) { stopping, collapsed, on, error ->
            Triple(stopping, collapsed, ReorderFlags(on, error))
        },
    ) { agents, types, switching, (stopping, collapsed, reorder) ->
        panelState(agents, types, switching, stopping, collapsed, reorder)
    }.stateIn(
        viewModelScope,
        SharingStarted.WhileSubscribed(5_000),
        panelState(
            agents = nodes(
                ConnectedLists(
                    sessions = sessionRepository.observeSessionList().value,
                    synced = isSynced(
                        sessionRepository.observeSessionsSynced().value,
                        agentEventBus.connection.value,
                    ),
                    workspaces = workspacesRepository.observeWorkspaces().value,
                ),
                agentRepository.observeAgents().value,
                otherAgentChannels.states.value,
                secureChannelManager.snapshot.value,
                workspaceOrderSaves.overrides.value,
            ),
            types = customAgentTypesRepository.observeTypes().value,
            switching = agentSwitchCoordinator.switchingAgentId.value,
            stopping = null,
            collapsed = folds.collapsed.value,
        ),
    )

    init {
        viewModelScope.launch {
            try {
                agentRepository.refreshAgents()
            } catch (_: Exception) {
                // The cached list from the agents screen still renders.
            }
        }
        // The workspaces cache is built on first use, which can be after the
        // connected agent's connect snapshot went by: its groups would then
        // lack every workspace until the next change.
        viewModelScope.launch {
            connectedLists.map { it.synced }.distinctUntilChanged().filter { it }.collect {
                workspacesRepository.seedIfEmpty()
            }
        }
        // Each other online agent's channel is held while the drawer is open.
        // "Online" is the account list's flag (kept fresh by the user events),
        // never a socket's state: an offline agent's socket is accepted, then
        // closed, and would read as connected for a moment.
        viewModelScope.launch {
            combine(panelOpen, agentRepository.observeAgents()) { open, agents ->
                if (!open) {
                    emptySet()
                } else {
                    agents.filter { it.online && it.agent_id != connectedAgentId }.mapTo(HashSet()) { it.agent_id }
                }
            }.distinctUntilChanged().collect { holdOnly(it) }
        }
    }

    private fun holdOnly(agentIds: Set<String>) {
        (holds.keys - agentIds).forEach { holds.remove(it)?.release() }
        (agentIds - holds.keys).forEach { holds[it] = otherAgentChannels.acquire(it) }
    }

    override fun onCleared() {
        holds.values.forEach(AgentChannelHold::release)
        holds.clear()
    }

    /** The drawer is open, or about to be (its target state), or closed. A closed drawer leaves the reorder view. */
    fun setPanelOpen(open: Boolean) {
        panelOpen.value = open
        if (!open) setReordering(false)
    }

    fun setReordering(on: Boolean) {
        reordering.value = on
        reorderError.value = null
    }

    /**
     * Saves the order the user dropped in one list of the reorder view:
     * [keys] is the whole list ([ReorderSection.entries]) in its new order.
     */
    fun reorder(sectionKey: String, keys: List<String>) {
        reorderError.value = null
        when {
            sectionKey == ONLINE_AGENTS_SECTION || sectionKey == OFFLINE_AGENTS_SECTION -> saveAgentOrder(sectionKey, keys)
            sectionKey.startsWith(WORKSPACES_SECTION_PREFIX) ->
                saveWorkspaceOrder(sectionKey.removePrefix(WORKSPACES_SECTION_PREFIX), keys)
        }
    }

    /** The account's whole order: the online agents, then the offline ones, as the tree lists them. */
    private fun saveAgentOrder(sectionKey: String, keys: List<String>) {
        val listed = uiState.value.agents.filter { it.listed }
        val online = listed.filter { it.online }.map { it.agentId }
        val offline = listed.filter { !it.online }.map { it.agentId }
        val next = if (sectionKey == ONLINE_AGENTS_SECTION) keys + offline else online + keys
        if (next == online + offline) return
        viewModelScope.launch {
            try {
                // Finishes even when the user leaves the screen right after the drop.
                withContext(NonCancellable) { agentRepository.reorderAgents(next) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                reorderError.value = REORDER_FAILED
            }
        }
    }

    /** [moved] is the agent's workspaces that hold a session, in their new order; the others keep their places. */
    private fun saveWorkspaceOrder(agentId: String, moved: List<String>) {
        val node = uiState.value.agents.firstOrNull { it.agentId == agentId } ?: return
        val base = node.groups.filter { it.configured }.mapNotNull { it.workspace }
        val names = mergeWorkspaceOrder(base, moved)
        if (names == base) return
        viewModelScope.launch {
            try {
                workspaceOrderSaves.save(agentId, names) {
                    if (agentId == connectedAgentId) {
                        workspacesRepository.reorderWorkspaces(names)
                    } else {
                        otherAgentChannels.reorderWorkspaces(agentId, names)
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                reorderError.value = REORDER_FAILED
            }
        }
    }

    fun toggleFold(key: String) = folds.toggle(key)

    /**
     * Unfolds the connected agent and its group [groupKey], where the session
     * on screen is: it is never left inside a folded node when a screen opens.
     */
    fun reveal(groupKey: String) {
        val agentId = connectedAgentId ?: return
        folds.expand(listOf(agentId, sessionsPanelGroupFoldKey(agentId, groupKey)))
    }

    /** The row disappears through the agent's `sessions.changed` push, so a
     *  success needs no refetch here. One stop at a time across the whole
     *  panel: it disables every stop control while one is in flight. A
     *  session of another agent ([agentId]) stops through that agent's channel. */
    fun stopSession(
        sessionId: String,
        force: Boolean,
        removeWorktree: Boolean = false,
        agentId: String? = null,
    ) {
        if (stoppingSessionId.value != null) return
        stoppingSessionId.value = sessionId
        if (agentId != null && agentId != connectedAgentId) {
            stopOnOtherAgent(agentId, sessionId, force, removeWorktree)
            return
        }
        // Positions are read before the request, in the panel's tree order:
        // the agent's push can drop the stopped row before the stop resolves.
        val snapshot = displayOrder(
            groupSessionsByWorkspace(
                sessionRepository.observeSessionList().value,
                orderedWorkspaces(
                    workspacesRepository.observeWorkspaces().value,
                    connectedAgentId?.let { workspaceOrderSaves.overrides.value[it] },
                ),
            ),
        )
        fun stopped() = SessionsPanelEvent.Stopped(
            sessionId,
            nearestOpenSessionId(snapshot, sessionRepository.observeSessionList().value, sessionId),
        )
        viewModelScope.launch {
            try {
                sessionRepository.deleteSession(sessionId, force, removeWorktree)
                _events.send(stopped())
            } catch (e: ApiException) {
                // A 404 means the session is already gone, so the stop the user
                // asked for has happened.
                _events.send(
                    if (e.code == 404) stopped()
                    else SessionsPanelEvent.StopFailed("Failed to stop session: ${e.message}"),
                )
            } catch (e: Exception) {
                _events.send(SessionsPanelEvent.StopFailed("Failed to stop session: ${e.message}"))
            } finally {
                stoppingSessionId.value = null
            }
        }
    }

    private fun stopOnOtherAgent(agentId: String, sessionId: String, force: Boolean, removeWorktree: Boolean) {
        viewModelScope.launch {
            try {
                otherAgentChannels.stopSession(agentId, sessionId, force, removeWorktree)
                // Not the session on screen: the screen only reports it.
                _events.send(SessionsPanelEvent.Stopped(sessionId, nextSessionId = null))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _events.send(SessionsPanelEvent.StopFailed("Failed to stop session: ${e.message}"))
            } finally {
                stoppingSessionId.value = null
            }
        }
    }

    /**
     * Switches to another agent and opens [destination] there, then
     * [sessionId] on top of its sessions list when given. The agent list is
     * fetched first: the cached one can name a computer removed or gone
     * offline elsewhere, and the switch drops the current connection before
     * it could fail, leaving the user with no computer.
     */
    fun openOnAgent(agentId: String, destination: SwitchDestination, sessionId: String? = null) {
        if (pendingSwitchAgentId.value != null || agentSwitchCoordinator.switchingAgentId.value != null) return
        // The id came from another agent's push and goes into a route.
        if (sessionId != null && !isValidSessionId(sessionId)) return
        pendingSwitchAgentId.value = agentId
        viewModelScope.launch {
            try {
                agentRepository.refreshAgents()
                val agent = agentRepository.observeAgents().value.firstOrNull { it.agent_id == agentId && it.online }
                if (agent == null) {
                    _events.send(SessionsPanelEvent.SwitchFailed("That computer is offline or no longer paired."))
                } else {
                    // Runs on the coordinator's app scope: the switch resets the
                    // back stack and ends this ViewModel.
                    agentSwitchCoordinator.switchAndOpen(agent, destination, sessionId)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _events.send(SessionsPanelEvent.SwitchFailed("Failed to connect: ${e.message}"))
            } finally {
                pendingSwitchAgentId.value = null
            }
        }
    }
}

/**
 * The closest open session to the stopped row — below first, then above,
 * widening outward. Positions come from [snapshot], the list as it was when the
 * stop was confirmed; a candidate must still be open in [current].
 */
internal fun nearestOpenSessionId(
    snapshot: List<SessionResponse>,
    current: List<SessionResponse>,
    stoppedId: String,
): String? {
    val index = snapshot.indexOfFirst { it.session_id == stoppedId }
    if (index < 0) return null
    val open = current
        .filter { it.state == "running" || it.state == "starting" }
        .mapTo(HashSet()) { it.session_id }
    for (distance in 1 until snapshot.size) {
        for (candidate in listOf(snapshot.getOrNull(index + distance), snapshot.getOrNull(index - distance))) {
            if (candidate != null && candidate.session_id in open) return candidate.session_id
        }
    }
    return null
}
