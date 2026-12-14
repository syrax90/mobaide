package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.events.AgentEvent
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.WorkspaceInfo
import com.mobaide.app.data.network.dto.WorkspaceOrderRequest
import com.mobaide.app.data.network.dto.WorkspaceUpdate
import com.mobaide.app.data.network.dto.WorkspaceWrite
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import java.util.concurrent.atomic.AtomicInteger

/** Typed 409 surface so the UI can distinguish rename/collision/in-use from
 *  unrelated exceptions. `detail` is the human-readable server message. */
class WorkspaceConflictException(val detail: String) : Exception(detail)

class WorkspacesRepository(
    private val restApi: RestApi,
    private val eventBus: AgentEventBus,
    sessionManager: SessionManager,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val _workspaces = MutableStateFlow<List<WorkspaceInfo>>(emptyList())

    // Bumped each time the connected computer is left, so a REST seed started
    // for one computer never fills the list of the next.
    private val computerEpoch = AtomicInteger()

    // Counts the pushed snapshots, so a reorder answer never lands over a newer
    // one; [snapshotLock] makes the count and the write one step.
    private var snapshots = 0
    private val snapshotLock = Any()

    // Lenient parser for `{"detail": "..."}` error bodies — used only to
    // extract the human-readable message. Never used for success decoding.
    private val errJson = Json { ignoreUnknownKeys = true; isLenient = true }

    init {
        scope.launch {
            eventBus.stream<AgentEvent.WorkspacesChanged>().collect { ev ->
                synchronized(snapshotLock) {
                    snapshots++
                    _workspaces.value = ev.workspaces
                }
            }
        }
        // Same rule as SessionRepository: the previous computer's workspaces
        // must not show for a computer that never sends a snapshot.
        scope.launch {
            sessionManager.authState.collect { state ->
                if (state != SessionManager.AuthState.FullyConnected) {
                    computerEpoch.incrementAndGet()
                    _workspaces.value = emptyList()
                }
            }
        }
    }

    /** One-shot fetch (still used as a fallback seed if the bus snapshot hasn't arrived). */
    suspend fun listWorkspaces(): List<WorkspaceInfo> = restApi.getWorkspaces()

    fun observeWorkspaces(): StateFlow<List<WorkspaceInfo>> = _workspaces.asStateFlow()

    /**
     * One-shot REST seed for a list the bus has not filled. This singleton is
     * built on first use, so the snapshot the agent pushes on connect can pass
     * before it subscribes (the bus has no replay). A snapshot that lands
     * first wins; a failure leaves the list to the next snapshot.
     */
    suspend fun seedIfEmpty() {
        if (_workspaces.value.isNotEmpty()) return
        val epoch = computerEpoch.get()
        val list = try {
            restApi.getWorkspaces()
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            return
        }
        if (epoch == computerEpoch.get()) _workspaces.compareAndSet(emptyList(), list)
    }

    // None of these mutate `_workspaces` directly (the reorder below aside): the server emits a
    // `projects.changed` event after every successful mutation, which the
    // init-block collector above applies to the StateFlow. This keeps the
    // client strictly server-authoritative for create/update/delete.

    suspend fun createWorkspace(body: WorkspaceWrite): WorkspaceInfo =
        mapConflict { restApi.createWorkspace(body) }

    suspend fun updateWorkspace(currentName: String, body: WorkspaceUpdate): WorkspaceInfo =
        mapConflict { restApi.updateWorkspace(currentName, body) }

    suspend fun deleteWorkspace(name: String) {
        mapConflict { restApi.deleteWorkspace(name) }
    }

    /**
     * The one mutation that takes its answer into the list: the answer is the
     * agent's whole re-sorted list, and a tree that shows the new order must
     * not wait for the `projects.changed` echo, which a down events socket
     * would never deliver. A snapshot that lands while the request runs may be
     * newer (a workspace added on another device), so it wins; the save's own
     * echo follows it.
     */
    suspend fun reorderWorkspaces(names: List<String>): List<WorkspaceInfo> {
        val epoch = computerEpoch.get()
        val before = synchronized(snapshotLock) { snapshots }
        val saved = mapConflict { restApi.reorderWorkspaces(WorkspaceOrderRequest(names)) }
        synchronized(snapshotLock) {
            if (epoch == computerEpoch.get() && snapshots == before) _workspaces.value = saved
        }
        return saved
    }

    private inline fun <T> mapConflict(block: () -> T): T =
        try {
            block()
        } catch (e: ApiException) {
            if (e.code == 409) throw WorkspaceConflictException(parseDetail(e.errorBody))
            throw e
        }

    private fun parseDetail(body: String): String {
        if (body.isBlank()) return "Conflict"
        return try {
            val obj = errJson.parseToJsonElement(body) as? JsonObject
            obj?.get("detail")?.jsonPrimitive?.contentOrNull ?: body
        } catch (_: Exception) {
            body
        }
    }
}
