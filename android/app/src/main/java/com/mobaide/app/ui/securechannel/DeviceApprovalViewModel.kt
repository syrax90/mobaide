package com.mobaide.app.ui.securechannel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.securechannel.ApprovalCode
import com.mobaide.app.data.securechannel.ApprovalCodeCheck
import com.mobaide.app.data.securechannel.ApprovalResult
import com.mobaide.app.data.securechannel.ComputerApproval
import com.mobaide.app.data.securechannel.DeviceApproval
import com.mobaide.app.data.securechannel.DeviceHello
import com.mobaide.app.ui.agents.CancellationException as ScanCancelled
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/** The dialog of one approval of a new device. No state holds the code or its secret. */
sealed interface ApprovalDialogState {
    data object Hidden : ApprovalDialogState

    /** Scan or paste the code. [error] tells why the last code was refused. */
    data class Input(val error: String? = null) : ApprovalDialogState

    data object Checking : ApprovalDialogState

    /** The new device is a browser: warn before the question. */
    data class BrowserWarning(val name: String) : ApprovalDialogState

    data class Confirm(val name: String, val platform: String) : ApprovalDialogState

    data class Working(val name: String) : ApprovalDialogState

    data class Done(val name: String, val computers: List<ComputerApproval>) : ApprovalDialogState

    /** This device has no encrypted computer in the account. Nothing was sent. */
    data object NoComputers : ApprovalDialogState

    data class Failed(val message: String, val computers: List<ComputerApproval> = emptyList()) :
        ApprovalDialogState

    /** The orders went out, but the sealed keys did not reach the relay. */
    data class NotFinished(val computers: List<ComputerApproval>) : ApprovalDialogState
}

/**
 * The approving side of "Approve a new device", for every screen that offers
 * it: the account Devices screen, the device list of a computer, and the
 * paste box and scanner of My Agents. The code stays in this ViewModel only.
 */
@HiltViewModel
class DeviceApprovalViewModel @Inject constructor(
    private val approval: DeviceApproval,
) : ViewModel() {
    private val _state = MutableStateFlow<ApprovalDialogState>(ApprovalDialogState.Hidden)
    val state: StateFlow<ApprovalDialogState> = _state.asStateFlow()

    private var code: ApprovalCode? = null
    private var job: Job? = null

    fun open() {
        if (_state.value is ApprovalDialogState.Working) return
        job?.cancel()
        code = null
        _state.value = if (approval.hasComputers()) ApprovalDialogState.Input() else ApprovalDialogState.NoComputers
    }

    /** A pasted or scanned approval code. */
    fun onCodeText(text: String) {
        if (_state.value is ApprovalDialogState.Working) return
        job?.cancel()
        code = null
        if (!approval.hasComputers()) {
            _state.value = ApprovalDialogState.NoComputers
            return
        }
        _state.value = ApprovalDialogState.Checking
        job = viewModelScope.launch {
            when (val check = approval.check(text.trim())) {
                is ApprovalCodeCheck.Refused -> _state.value = ApprovalDialogState.Input(check.message)
                is ApprovalCodeCheck.Accepted -> {
                    code = check.code
                    _state.value = if (check.code.platform == DeviceHello.PLATFORM_WEB) {
                        ApprovalDialogState.BrowserWarning(check.code.name)
                    } else {
                        ApprovalDialogState.Confirm(check.code.name, check.code.platform)
                    }
                }
            }
        }
    }

    fun onScanResult(result: Result<String>) {
        result.fold(
            onSuccess = ::onCodeText,
            onFailure = { error ->
                if (error !is ScanCancelled) _state.value = ApprovalDialogState.Input(SecureChannelCopy.SCAN_FAILED)
            },
        )
    }

    fun continueAfterWarning() {
        val pending = code ?: return
        if (_state.value !is ApprovalDialogState.BrowserWarning) return
        _state.value = ApprovalDialogState.Confirm(pending.name, pending.platform)
    }

    fun approve() {
        val pending = code ?: return
        if (_state.value !is ApprovalDialogState.Confirm) return
        code = null
        _state.value = ApprovalDialogState.Working(pending.name)
        job = viewModelScope.launch {
            _state.value = when (val result = approval.approve(pending)) {
                is ApprovalResult.Done -> ApprovalDialogState.Done(pending.name, result.computers)
                ApprovalResult.NoComputers -> ApprovalDialogState.NoComputers
                is ApprovalResult.Failed -> ApprovalDialogState.Failed(result.message, result.computers)
                is ApprovalResult.KeysNotDelivered -> ApprovalDialogState.NotFinished(result.computers)
            }
        }
    }

    fun dismiss() {
        if (_state.value is ApprovalDialogState.Working) return
        job?.cancel()
        code = null
        _state.value = ApprovalDialogState.Hidden
    }
}
