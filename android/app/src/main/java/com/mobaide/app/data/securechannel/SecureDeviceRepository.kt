package com.mobaide.app.data.securechannel

import com.mobaide.app.data.events.AgentEvent
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.dto.SecureDeviceListResponse
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

sealed interface SecureDeviceListState {
    data object Loading : SecureDeviceListState

    data class Loaded(val list: SecureDeviceListResponse) : SecureDeviceListState

    /** The agent answered 404: it is older than device management. */
    data object UpdateComputer : SecureDeviceListState

    data class Failed(val message: String) : SecureDeviceListState
}

/**
 * The device list of each pinned computer, read with `GET /api/secure/devices`
 * on its request channel. The source of truth for the device list screens.
 * A `secure_devices.changed` event of the connected computer reads its list
 * again; the event itself is only a trigger.
 */
class SecureDeviceRepository(
    private val orders: SecureOrders,
    agentEventBus: AgentEventBus,
    private val connectedAgentId: () -> String?,
    scope: CoroutineScope,
    private val nowSeconds: () -> Long = { System.currentTimeMillis() / 1000L },
) {
    private val json = Json { ignoreUnknownKeys = true }
    private val _lists = MutableStateFlow<Map<String, SecureDeviceListState>>(emptyMap())

    /** Agent ID → the state of its device list. */
    val lists: StateFlow<Map<String, SecureDeviceListState>> = _lists.asStateFlow()

    init {
        scope.launch {
            agentEventBus.stream<AgentEvent.SecureDevicesChanged>().collect {
                val agentId = connectedAgentId() ?: return@collect
                if (agentId in _lists.value) refresh(agentId)
            }
        }
    }

    suspend fun refresh(agentId: String) {
        if (_lists.value[agentId] !is SecureDeviceListState.Loaded) set(agentId, SecureDeviceListState.Loading)
        val response = orders.call(agentId, "GET", SecureOrderPaths.DEVICES)
        set(agentId, stateOf(response))
    }

    /**
     * A remove order for one device of this computer, with the time of the
     * user's order. It waits in the queue when it gets no answer. [deviceName]
     * is the name of the device record, for the list of waiting orders.
     */
    suspend fun remove(agentId: String, deviceKey: String, deviceName: String? = null): OrderResult {
        val body = buildJsonObject {
            put("device_key", deviceKey)
            put("ordered_at", nowSeconds())
        }
        // This agent served the device list, so it takes orders.
        val result = orders.sendOrQueue(
            agentId,
            SecureOrderPaths.REMOVE,
            body,
            checkCapability = false,
            deviceName = deviceName,
        )
        if (result is OrderResult.Answered) refresh(agentId)
        return result
    }

    /** Changes the browser setting. Not queued: the user sees the answer at once. Null when it worked. */
    suspend fun setRefuseBrowsers(agentId: String, refuse: Boolean): String? =
        putSettings(agentId, buildJsonObject { put("refuse_browsers", refuse) }) { it.copy(refuse_browsers = refuse) }

    /**
     * Turns strict mode on or off, and with [refuseBrowsers] refuses browsers
     * in the same order. Not queued, like the browser setting. Null when it
     * worked. Send it only to an agent whose list has `strict_mode`: an older
     * agent refuses a body without `refuse_browsers`.
     */
    suspend fun setStrictMode(agentId: String, strict: Boolean, refuseBrowsers: Boolean = false): String? {
        val body = buildJsonObject {
            put("strict_mode", strict)
            if (refuseBrowsers) put("refuse_browsers", true)
        }
        return putSettings(agentId, body) {
            it.copy(strict_mode = strict, refuse_browsers = refuseBrowsers || it.refuse_browsers)
        }
    }

    private suspend fun putSettings(
        agentId: String,
        body: JsonObject,
        applied: (SecureDeviceListResponse) -> SecureDeviceListResponse,
    ): String? {
        val response = orders.call(
            agentId,
            SecureOrders.methodFor(SecureOrderPaths.SETTINGS),
            SecureOrderPaths.SETTINGS,
            body,
        )
        return when (response.status) {
            200 -> {
                _lists.update { lists ->
                    val loaded = lists[agentId] as? SecureDeviceListState.Loaded ?: return@update lists
                    lists + (agentId to loaded.copy(list = applied(loaded.list)))
                }
                null
            }
            404 -> UPDATE_COMPUTER
            // A code such as `browsers_cannot_weaken` is not a text for the user.
            else -> SecureOrders.detailOf(response)?.takeUnless(DETAIL_CODE::matches) ?: CHANGE_FAILED
        }
    }

    private fun stateOf(response: SecureResponse): SecureDeviceListState = when (response.status) {
        200 -> try {
            SecureDeviceListState.Loaded(
                json.decodeFromJsonElement(SecureDeviceListResponse.serializer(), checkNotNull(response.body)),
            )
        } catch (e: Exception) {
            SecureDeviceListState.Failed(LOAD_FAILED)
        }
        404 -> SecureDeviceListState.UpdateComputer
        else -> SecureDeviceListState.Failed(SecureOrders.detailOf(response) ?: LOAD_FAILED)
    }

    private fun set(agentId: String, state: SecureDeviceListState) = _lists.update { it + (agentId to state) }

    companion object {
        const val UPDATE_COMPUTER = "Update Mobaide on this computer to manage its devices here."
        const val LOAD_FAILED = "Could not load the devices of this computer. Try again."
        const val CHANGE_FAILED = "The computer did not take the change. Try again."
        private val DETAIL_CODE = Regex("^[a-z_]+$")
    }
}
