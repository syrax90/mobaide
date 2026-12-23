package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.auth.requireAccessToken
import com.mobaide.app.data.network.CentralApi
import com.mobaide.app.data.network.dto.CustomAgentTypeDto
import com.mobaide.app.data.network.dto.SessionModeOrderDto
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** The custom agent types that the connected computer keeps. */
data class ComputerCustomTypes(
    val agentId: String,
    val types: List<CustomAgentTypeDto>,
)

/**
 * The cache behind the create-session mode picker: the custom agent types of
 * the connected computer, and the account's order of the cards.
 *
 * [ComputerCustomTypesRepository] reads and changes the types, and puts them
 * here. A computer that keeps no list of its own has no custom types.
 *
 * The order names built-in modes and custom types by mode id. It comes from
 * `GET /api/session-mode-order` and the `session_mode_order.updated` push of
 * the central server. [observeModeOrder] is the order to show: a save in
 * flight shows its own order until the server confirms it. The user id is
 * captured before each of these calls, and the cache write is skipped when it
 * changed by the time the response lands.
 */
class CustomAgentTypesRepository(
    private val centralApi: CentralApi,
    private val userIdentityStore: UserIdentityStore,
) {
    private val typesLock = Any()
    private val _computerTypes = MutableStateFlow<ComputerCustomTypes?>(null)
    private val _types = MutableStateFlow<List<CustomAgentTypeDto>>(emptyList())

    // Saves outlive the screen that started them, so leaving the wizard right
    // after a drop still stores the new order.
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val orderLock = Any()
    private val saveMutex = Mutex()
    private var serverModeOrder = SessionModeOrderDto()
    private var pendingModeOrder: List<String>? = null
    private val _modeOrder = MutableStateFlow<List<String>>(emptyList())

    fun observeTypes(): StateFlow<List<CustomAgentTypeDto>> = _types.asStateFlow()

    fun observeComputerTypes(): StateFlow<ComputerCustomTypes?> = _computerTypes.asStateFlow()

    /** The connected computer's own list, or null for a computer that keeps none. */
    fun setComputerTypes(value: ComputerCustomTypes?) = synchronized(typesLock) {
        _computerTypes.value = value
        publishTypesLocked()
    }

    /**
     * The computer [agentId] keeps its own list, which is empty until it
     * arrives. A list it already has stays.
     */
    fun seedComputerTypes(agentId: String) = synchronized(typesLock) {
        if (_computerTypes.value?.agentId == agentId) return@synchronized
        _computerTypes.value = ComputerCustomTypes(agentId, emptyList())
        publishTypesLocked()
    }

    /** The computer [agentId] does not keep its own list (any more). */
    fun dropComputerTypes(agentId: String) = synchronized(typesLock) {
        if (_computerTypes.value?.agentId != agentId) return@synchronized
        _computerTypes.value = null
        publishTypesLocked()
    }

    private fun publishTypesLocked() {
        _types.value = _computerTypes.value?.types.orEmpty()
    }

    fun observeModeOrder(): StateFlow<List<String>> = _modeOrder.asStateFlow()

    suspend fun refreshModeOrder() {
        val owner = userIdentityStore.getUserId()
        val token = userIdentityStore.requireAccessToken()
        val order = centralApi.getSessionModeOrder(token)
        if (userIdentityStore.getUserId() == owner) {
            applyModeOrder(order)
        }
    }

    /**
     * Save [order] and show it at once. Saves run one at a time, in call
     * order, so a later drop is never overtaken by an earlier one. On failure
     * the order falls back to the last one the server confirmed and the
     * exception reaches the caller.
     */
    suspend fun saveModeOrder(order: List<String>) {
        val owner = userIdentityStore.getUserId()
        synchronized(orderLock) {
            pendingModeOrder = order
            publishModeOrderLocked()
        }
        // UNDISPATCHED: the body runs here up to `withLock`, so saves queue at
        // the mutex in call order rather than in Dispatchers.Default's order.
        scope.async(start = CoroutineStart.UNDISPATCHED) {
            try {
                val saved = saveMutex.withLock {
                    // A save queued before a sign-out must not run with the next
                    // account's token and write this account's order into it.
                    if (userIdentityStore.getUserId() != owner) return@withLock null
                    centralApi.putSessionModeOrder(userIdentityStore.requireAccessToken(), order)
                }
                if (saved != null && userIdentityStore.getUserId() == owner) applyModeOrder(saved)
            } finally {
                synchronized(orderLock) {
                    if (pendingModeOrder == order) {
                        pendingModeOrder = null
                        publishModeOrderLocked()
                    }
                }
            }
        }.await()
    }

    /** Apply a server snapshot; one older than the cached version is dropped. */
    fun applyModeOrder(order: SessionModeOrderDto) {
        synchronized(orderLock) {
            if (order.version < serverModeOrder.version) return
            serverModeOrder = order
            if (pendingModeOrder == order.order) pendingModeOrder = null
            publishModeOrderLocked()
        }
    }

    private fun publishModeOrderLocked() {
        _modeOrder.value = pendingModeOrder ?: serverModeOrder.order
    }

    fun clear() {
        synchronized(typesLock) {
            _computerTypes.value = null
            publishTypesLocked()
        }
        synchronized(orderLock) {
            serverModeOrder = SessionModeOrderDto()
            pendingModeOrder = null
            publishModeOrderLocked()
        }
    }
}
