package com.mobaide.app.ui.devices

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.network.dto.DeviceResponse
import com.mobaide.app.data.repository.DeviceRepository
import com.mobaide.app.data.securechannel.ComputerRemoval
import com.mobaide.app.data.securechannel.SecureOrders
import com.mobaide.app.data.securechannel.WaitingOrder
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class DevicesUiState(
    val devices: List<DeviceResponse> = emptyList(),
    val currentDeviceId: String? = null,
    val isLoading: Boolean = false,
    val error: String? = null,
    val revokeTarget: DeviceResponse? = null,
    /** What each encrypted computer did with the remove order of the last revoke. Null: no dialog. */
    val removal: List<ComputerRemoval>? = null,
    /** True while the remove orders of the last revoke wait for the computers' answers. */
    val removalSending: Boolean = false,
    /** The orders of this device that wait for their computers, in queue order. */
    val waitingOrders: List<WaitingOrder> = emptyList(),
)

@HiltViewModel
class DevicesViewModel @Inject constructor(
    private val deviceRepository: DeviceRepository,
    private val deviceIdentityStore: DeviceIdentityStore,
    private val secureOrders: SecureOrders,
) : ViewModel() {

    private val _uiState = MutableStateFlow(DevicesUiState())
    val uiState: StateFlow<DevicesUiState> = _uiState.asStateFlow()

    init {
        viewModelScope.launch {
            _uiState.update {
                it.copy(currentDeviceId = deviceIdentityStore.getOrCreateDeviceId())
            }
        }
        viewModelScope.launch {
            secureOrders.waitingOrders().collect { orders ->
                _uiState.update { it.copy(waitingOrders = orders) }
            }
        }
        refresh()
    }

    fun refresh() {
        viewModelScope.launch {
            _uiState.update { it.copy(isLoading = true, error = null) }
            try {
                val devices = deviceRepository.listDevices()
                _uiState.update { it.copy(devices = devices) }
            } catch (t: Throwable) {
                _uiState.update {
                    it.copy(error = t.message ?: "Failed to load devices")
                }
            } finally {
                _uiState.update { it.copy(isLoading = false) }
            }
        }
    }

    fun clearError() {
        _uiState.update { it.copy(error = null) }
    }

    fun showRevokeConfirm(device: DeviceResponse) {
        _uiState.update { it.copy(revokeTarget = device) }
    }

    fun dismissRevokeConfirm() {
        _uiState.update { it.copy(revokeTarget = null) }
    }

    fun confirmRevoke(device: DeviceResponse) {
        _uiState.update { it.copy(revokeTarget = null) }
        val orderedAt = System.currentTimeMillis() / 1000L
        viewModelScope.launch {
            try {
                deviceRepository.revokeDevice(device.device_id)
                _uiState.update {
                    it.copy(devices = it.devices.filterNot { d -> d.device_id == device.device_id })
                }
            } catch (t: Throwable) {
                _uiState.update {
                    it.copy(error = t.message ?: "Failed to revoke device")
                }
                return@launch
            }
            // The computers drop the device's keys too. Revoking this device signs out instead.
            if (device.device_id == _uiState.value.currentDeviceId) return@launch
            // The orders run on the app scope: leaving this screen does not stop them.
            _uiState.update { it.copy(removalSending = true) }
            try {
                val removal = secureOrders.removeFromAgents(device.device_id, orderedAt, device.name).await()
                if (removal.isNotEmpty()) _uiState.update { it.copy(removal = removal) }
            } finally {
                _uiState.update { it.copy(removalSending = false) }
            }
        }
    }

    fun dismissRemoval() {
        _uiState.update { it.copy(removal = null) }
    }
}
