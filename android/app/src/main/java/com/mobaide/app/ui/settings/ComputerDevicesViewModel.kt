package com.mobaide.app.ui.settings

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.DeviceResponse
import com.mobaide.app.data.network.dto.SecureDeviceListResponse
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.DeviceRepository
import com.mobaide.app.data.securechannel.DeviceHello
import com.mobaide.app.data.securechannel.OrderResult
import com.mobaide.app.data.securechannel.SecureChannelManager
import com.mobaide.app.data.securechannel.SecureDeviceListState
import com.mobaide.app.data.securechannel.SecureDeviceRepository
import com.mobaide.app.ui.securechannel.DeviceApprovalCopy
import com.mobaide.app.ui.sessions.relativeTime
import dagger.hilt.android.lifecycle.HiltViewModel
import java.util.Locale
import javax.inject.Inject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** One device of a computer's device list, ready to show. */
data class ComputerDeviceRow(
    val deviceKey: String,
    val name: String,
    val platform: String,
    /** "Added by pairing" or "Approved by <name>". */
    val addedBy: String,
    val lastSeen: String,
    val isThisDevice: Boolean,
)

sealed interface ComputerDevicesContent {
    /** The computer is not encrypted on this device: the section shows only a hint. */
    data object NotEncrypted : ComputerDevicesContent

    data object Offline : ComputerDevicesContent

    data object Loading : ComputerDevicesContent

    data object UpdateComputer : ComputerDevicesContent

    data class Failed(val message: String) : ComputerDevicesContent

    data class Loaded(
        val devices: List<ComputerDeviceRow>,
        val allowBrowsers: Boolean,
        /** Null for an agent that is older than strict mode: no switch then. */
        val strictMode: Boolean? = null,
    ) : ComputerDevicesContent
}

/** The question before strict mode goes on. */
sealed interface StrictModeConfirm {
    /** The devices of the account are being read. */
    data object Checking : StrictModeConfirm

    /**
     * [devices] are the names of the account devices that are not on the
     * device list of this computer; null when the account list could not be read.
     * [refuseBrowsers] is the "Also refuse browsers" choice, null while the
     * computer refuses browsers already. [browsersEnrolled]: a browser is on
     * the device list of this computer.
     */
    data class Ready(
        val devices: List<String>?,
        val refuseBrowsers: Boolean? = null,
        val browsersEnrolled: Boolean = false,
    ) : StrictModeConfirm
}

data class ComputerDevicesUiState(
    /** False when no computer is connected: the section is not shown. */
    val visible: Boolean = false,
    val content: ComputerDevicesContent = ComputerDevicesContent.Loading,
    val removeTarget: ComputerDeviceRow? = null,
    val strictConfirm: StrictModeConfirm? = null,
    /** The question before strict mode goes off. */
    val strictOffConfirm: Boolean = false,
    /** An order is on its way: the controls wait. */
    val busy: Boolean = false,
)

/**
 * The device list of the connected computer, read and changed with orders on
 * its secure request channel. [SecureDeviceRepository] holds the list and
 * reads it again on `secure_devices.changed`. The browser setting and strict
 * mode are orders too, never queued.
 */
@HiltViewModel
class ComputerDevicesViewModel @Inject constructor(
    private val repository: SecureDeviceRepository,
    manager: SecureChannelManager,
    agentRepository: AgentRepository,
    tokenStore: TokenStore,
    private val deviceRepository: DeviceRepository,
) : ViewModel() {
    private val agentId: String? = tokenStore.getAgentId()
    private val local = MutableStateFlow(LocalState())
    private val _messages = Channel<String>(Channel.BUFFERED)

    /** One-shot texts for the screen's snackbar. */
    val messages: Flow<String> = _messages.receiveAsFlow()

    private var refreshJob: Job? = null
    private var strictCheckJob: Job? = null

    private val reachable = combine(manager.snapshot, agentRepository.observeAgents()) { snapshot, agents ->
        val id = agentId
        val pinned = id != null && snapshot.ready && id in snapshot.pins
        val online = agents.firstOrNull { it.agent_id == id }?.online ?: false
        pinned to online
    }.distinctUntilChanged()

    val uiState: StateFlow<ComputerDevicesUiState> = combine(reachable, repository.lists, local) { (pinned, online), lists, local ->
        val id = agentId ?: return@combine ComputerDevicesUiState()
        val content = when {
            !pinned -> ComputerDevicesContent.NotEncrypted
            !online -> ComputerDevicesContent.Offline
            else -> contentOf(lists[id], local)
        }
        ComputerDevicesUiState(
            visible = true,
            content = content,
            removeTarget = local.removeTarget,
            strictConfirm = local.strictConfirm,
            strictOffConfirm = local.strictOffConfirm,
            busy = local.busy,
        )
    }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), ComputerDevicesUiState())

    init {
        // The list is read when the computer is encrypted and online, and again each time it comes online.
        viewModelScope.launch {
            reachable.map { (pinned, online) -> pinned && online }.distinctUntilChanged().collect { ready ->
                if (ready) refresh()
            }
        }
    }

    fun refresh() {
        val id = agentId ?: return
        if (refreshJob?.isActive == true) return
        refreshJob = viewModelScope.launch { repository.refresh(id) }
    }

    fun askRemove(row: ComputerDeviceRow) {
        if (row.isThisDevice) return
        local.update { it.copy(removeTarget = row) }
    }

    fun dismissRemove() = local.update { it.copy(removeTarget = null) }

    fun confirmRemove() {
        val id = agentId ?: return
        val row = local.value.removeTarget ?: return
        local.update { it.copy(removeTarget = null, busy = true) }
        // The name of the record, not the row's: a record with no name waits as "a device".
        val recordName = (repository.lists.value[id] as? SecureDeviceListState.Loaded)?.list?.devices
            ?.firstOrNull { it.device_key == row.deviceKey }?.name
        viewModelScope.launch {
            val message = when (val result = repository.remove(id, row.deviceKey, recordName)) {
                is OrderResult.Answered -> when (result.response.status) {
                    in 200..299 -> null
                    404 -> DeviceApprovalCopy.UPDATE_COMPUTER
                    else -> DeviceApprovalCopy.REMOVE_REFUSED
                }
                // Kept in the queue: the order goes out when the computer is back.
                OrderResult.Queued -> DeviceApprovalCopy.REMOVE_WAITING
                OrderResult.UpdateComputer -> DeviceApprovalCopy.UPDATE_COMPUTER
                is OrderResult.NotSent -> result.detail
            }
            local.update { it.copy(busy = false) }
            message?.let { _messages.send(it) }
        }
    }

    /** The switch shows the new value at once, and the old one again when the computer refuses it. */
    fun setAllowBrowsers(allow: Boolean) {
        val id = agentId ?: return
        local.update { it.copy(allowBrowsers = allow, busy = true) }
        viewModelScope.launch {
            val error = repository.setRefuseBrowsers(id, refuse = !allow)
            local.update { it.copy(allowBrowsers = null, busy = false) }
            error?.let { _messages.send(it) }
        }
    }

    /**
     * Strict mode goes on only after a question that names the account
     * devices this computer will refuse, and offers to refuse browsers too
     * while the computer allows them; it goes off only after a question too.
     */
    fun setStrictMode(strict: Boolean) {
        if (!strict) {
            local.update { it.copy(strictOffConfirm = true) }
            return
        }
        val id = agentId ?: return
        val list = (repository.lists.value[id] as? SecureDeviceListState.Loaded)?.list ?: return
        val refuseBrowsers = if (list.refuse_browsers) null else true
        val browsersEnrolled = list.devices.any { it.platform == DeviceHello.PLATFORM_WEB }
        local.update { it.copy(strictConfirm = StrictModeConfirm.Checking) }
        strictCheckJob?.cancel()
        strictCheckJob = viewModelScope.launch {
            val devices = try {
                notEnrolled(deviceRepository.listDevices(), list)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                null
            }
            local.update { state ->
                if (state.strictConfirm == null) {
                    state
                } else {
                    state.copy(strictConfirm = StrictModeConfirm.Ready(devices, refuseBrowsers, browsersEnrolled))
                }
            }
        }
    }

    fun setStrictRefuseBrowsers(refuse: Boolean) = local.update { state ->
        val ready = state.strictConfirm as? StrictModeConfirm.Ready
        if (ready == null || ready.refuseBrowsers == null) {
            state
        } else {
            state.copy(strictConfirm = ready.copy(refuseBrowsers = refuse))
        }
    }

    fun confirmStrictMode() {
        val ready = local.value.strictConfirm as? StrictModeConfirm.Ready ?: return
        local.update { it.copy(strictConfirm = null) }
        sendStrictMode(true, refuseBrowsers = ready.refuseBrowsers == true)
    }

    fun confirmStrictModeOff() {
        if (!local.value.strictOffConfirm) return
        local.update { it.copy(strictOffConfirm = false) }
        sendStrictMode(false)
    }

    fun dismissStrictMode() {
        strictCheckJob?.cancel()
        local.update { it.copy(strictConfirm = null, strictOffConfirm = false) }
    }

    /**
     * Like the browser setting: the switches show the new values at once, and
     * go back when the order fails. [refuseBrowsers] goes in the same order.
     */
    private fun sendStrictMode(strict: Boolean, refuseBrowsers: Boolean = false) {
        val id = agentId ?: return
        local.update {
            it.copy(strictMode = strict, allowBrowsers = if (refuseBrowsers) false else it.allowBrowsers, busy = true)
        }
        viewModelScope.launch {
            val error = repository.setStrictMode(id, strict, refuseBrowsers)
            local.update {
                it.copy(strictMode = null, allowBrowsers = if (refuseBrowsers) null else it.allowBrowsers, busy = false)
            }
            error?.let { _messages.send(it) }
        }
    }

    private fun contentOf(state: SecureDeviceListState?, local: LocalState): ComputerDevicesContent = when (state) {
        null, SecureDeviceListState.Loading -> ComputerDevicesContent.Loading
        SecureDeviceListState.UpdateComputer -> ComputerDevicesContent.UpdateComputer
        is SecureDeviceListState.Failed -> ComputerDevicesContent.Failed(state.message)
        is SecureDeviceListState.Loaded -> ComputerDevicesContent.Loaded(
            devices = rowsOf(state.list),
            allowBrowsers = local.allowBrowsers ?: !state.list.refuse_browsers,
            strictMode = state.list.strict_mode?.let { local.strictMode ?: it },
        )
    }

    private data class LocalState(
        val removeTarget: ComputerDeviceRow? = null,
        val busy: Boolean = false,
        /** The value of the switch while its order is on its way. */
        val allowBrowsers: Boolean? = null,
        /** The value of the strict mode switch while its order is on its way. */
        val strictMode: Boolean? = null,
        val strictConfirm: StrictModeConfirm? = null,
        val strictOffConfirm: Boolean = false,
    )

    companion object {

        /**
         * The names of the account devices whose `device_id` is not on the
         * device list of the computer (IDs compared without case; blank IDs
         * match nothing and are left out).
         */
        fun notEnrolled(accountDevices: List<DeviceResponse>, list: SecureDeviceListResponse): List<String> {
            val enrolled = list.devices.mapNotNullTo(HashSet()) { record ->
                record.device_id.takeIf { it.isNotBlank() }?.lowercase(Locale.ROOT)
            }
            return accountDevices
                .filter { it.device_id.isNotBlank() && it.device_id.lowercase(Locale.ROOT) !in enrolled }
                .map { device -> device.name?.takeIf { it.isNotBlank() } ?: DeviceApprovalCopy.UNNAMED_DEVICE }
        }

        /** This device first, then by name. */
        fun rowsOf(list: SecureDeviceListResponse, nowMs: Long = System.currentTimeMillis()): List<ComputerDeviceRow> {
            val names = list.devices.associate { it.device_key to it.name }
            return list.devices.map { device ->
                ComputerDeviceRow(
                    deviceKey = device.device_key,
                    name = device.name.ifBlank { device.device_key.take(8) },
                    platform = DeviceApprovalCopy.platformLabel(device.platform),
                    addedBy = when {
                        device.added_by == "approval" ->
                            device.approved_by?.let(names::get)?.takeIf { it.isNotBlank() }
                                ?.let(DeviceApprovalCopy::approvedBy)
                                ?: DeviceApprovalCopy.APPROVED_BY_UNKNOWN
                        else -> DeviceApprovalCopy.ADDED_BY_PAIRING
                    },
                    lastSeen = relativeTime(device.last_seen_at, nowMs)
                        ?.let { time ->
                            DeviceApprovalCopy.lastSeen(if (time == "Just now" || time == "Yesterday") time.lowercase() else time)
                        }
                        ?: DeviceApprovalCopy.NEVER_SEEN,
                    isThisDevice = device.device_key == list.this_device,
                )
            }.sortedWith(compareByDescending<ComputerDeviceRow> { it.isThisDevice }.thenBy { it.name.lowercase() })
        }
    }
}
