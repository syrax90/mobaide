package com.mobaide.app.ui.securechannel

import com.mobaide.app.data.securechannel.EnrolResult
import com.mobaide.app.data.securechannel.EnrolmentCodeCheck
import com.mobaide.app.data.securechannel.SecureChannelEnrolment
import com.mobaide.app.ui.agents.CancellationException as ScanCancelled
import com.mobaide.app.ui.agents.ParsedQrPairingPayload
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** The dialog of one enrolment. No state holds a key or a secret. */
sealed interface EnrolDialogState {
    data object Hidden : EnrolDialogState

    /** [agentName] is empty while the code is checked. */
    data class Working(val agentName: String) : EnrolDialogState

    data class ConfirmReplace(
        val agentName: String,
        val savedFingerprint: String,
        val newFingerprint: String,
    ) : EnrolDialogState

    /**
     * [afterPairing] is true when the same scan also paired the computer.
     * [otherDevices]: the account has other devices, which need an approval
     * for this computer.
     */
    data class Done(val agentName: String, val afterPairing: Boolean, val otherDevices: Boolean = false) :
        EnrolDialogState

    data class Failed(val message: String) : EnrolDialogState
}

/** The values of one enrolment. It holds the pairing secret, so it is in no UI state and it never prints. */
class EnrolmentRequest(
    val agentId: String,
    val agentName: String,
    val agentKey: String,
    val pairingSecret: String,
) {
    override fun toString(): String = "EnrolmentRequest"
}

/**
 * The steps of one enrolment for a screen: check the code, enrol, ask before a
 * pinned key is replaced. The owner shows [state] with `EnrolmentDialogs`.
 */
class EnrolmentFlow(
    private val enrolment: SecureChannelEnrolment,
    private val scope: CoroutineScope,
) {
    private val _state = MutableStateFlow<EnrolDialogState>(EnrolDialogState.Hidden)
    val state: StateFlow<EnrolDialogState> = _state.asStateFlow()

    private var pending: EnrolmentRequest? = null
    private var afterPairing = false
    private var otherDevices: Deferred<Boolean>? = null
    private var job: Job? = null

    /** A scanned enrolment code: the code shown by `mobaide-agent devices add`. */
    fun startFromCode(code: ParsedQrPairingPayload) {
        job?.cancel()
        _state.value = EnrolDialogState.Working("")
        job = scope.launch {
            when (val check = enrolment.checkEnrolmentCode(code.relayUrl, code.agentId, code.expUnix)) {
                is EnrolmentCodeCheck.Refused -> _state.value = EnrolDialogState.Failed(check.message)
                is EnrolmentCodeCheck.Accepted -> {
                    pending = EnrolmentRequest(code.agentId, check.agentName, code.agentKey, code.pairingSecret)
                    afterPairing = false
                    otherDevices = null
                    run(replace = false)
                }
            }
        }
    }

    /**
     * A scan or a paste on a screen that only enrols: an enrolment code
     * starts the enrolment, and a code that pairs a new computer belongs in
     * My Agents.
     */
    fun startFromScan(result: Result<ParsedQrPairingPayload>) {
        result.fold(
            onSuccess = { code ->
                if (code.isEnrolmentCode) startFromCode(code) else fail(SecureChannelCopy.PAIRING_CODE_HERE)
            },
            onFailure = { error ->
                if (error !is ScanCancelled) fail(error.message ?: SecureChannelCopy.SCAN_FAILED)
            },
        )
    }

    /**
     * The second half of a pairing with a `MOBA2` code, when the computer is
     * online. [otherDevices] reads whether the account has other devices.
     */
    fun startAfterPairing(request: EnrolmentRequest, otherDevices: Deferred<Boolean>? = null) {
        job?.cancel()
        pending = request
        afterPairing = true
        this.otherDevices = otherDevices
        job = scope.launch { run(replace = false) }
    }

    fun confirmReplace() {
        if (_state.value !is EnrolDialogState.ConfirmReplace) return
        job = scope.launch { run(replace = true) }
    }

    fun fail(message: String) {
        job?.cancel()
        pending = null
        _state.value = EnrolDialogState.Failed(message)
    }

    fun dismiss() {
        if (_state.value is EnrolDialogState.Working) return
        pending = null
        _state.value = EnrolDialogState.Hidden
    }

    private suspend fun run(replace: Boolean) {
        val request = pending ?: return
        _state.value = EnrolDialogState.Working(request.agentName)
        when (val result = enrolment.enrol(request.agentId, request.agentKey, request.pairingSecret, replace)) {
            EnrolResult.Enrolled -> {
                pending = null
                showDone(request.agentName)
            }
            is EnrolResult.ConfirmReplace -> _state.value = EnrolDialogState.ConfirmReplace(
                agentName = request.agentName,
                savedFingerprint = result.savedFingerprint,
                newFingerprint = result.newFingerprint,
            )
            is EnrolResult.Failed -> {
                pending = null
                _state.value = EnrolDialogState.Failed(
                    if (afterPairing) SecureChannelCopy.pairedNotEncrypted(result.message) else result.message,
                )
            }
        }
    }

    /**
     * The result never waits for the read of the other devices: it names
     * them at once when the read is done, or later when it ends in time. A
     * failed or slow read adds nothing.
     */
    private suspend fun showDone(agentName: String) {
        val others = otherDevices.takeIf { afterPairing }
        otherDevices = null
        val done = EnrolDialogState.Done(agentName, afterPairing, others?.takeIf { it.isCompleted }?.answer() == true)
        _state.value = done
        if (others == null || others.isCompleted) return
        scope.launch {
            val found = withTimeoutOrNull(OTHER_DEVICES_WAIT_MS) { others.answer() } == true
            if (found && _state.value == done) _state.value = done.copy(otherDevices = true)
        }
    }

    private suspend fun Deferred<Boolean>.answer(): Boolean = try {
        await()
    } catch (e: CancellationException) {
        if (isCancelled) false else throw e
    } catch (e: Exception) {
        false
    }

    private companion object {
        const val OTHER_DEVICES_WAIT_MS = 5_000L
    }
}
