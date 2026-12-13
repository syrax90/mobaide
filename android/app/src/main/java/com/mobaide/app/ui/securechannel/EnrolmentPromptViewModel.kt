package com.mobaide.app.ui.securechannel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.data.securechannel.EnrolmentPrompt
import com.mobaide.app.data.securechannel.PromptComputer
import com.mobaide.app.data.securechannel.SecureChannelEnrolment
import com.mobaide.app.ui.agents.CancellationException as ScanCancelled
import com.mobaide.app.ui.agents.NOT_A_CODE
import com.mobaide.app.ui.agents.ParsedQrPairingPayload
import com.mobaide.app.ui.agents.parsePairingCode
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** What "Use a code from the computer" shows: the steps of "Secure this computer", the paste box, or a scan. */
sealed interface PromptCodeEntry {
    /** [state] selects the title of the steps. [offerApproval]: the steps of one computer, as its row shows them. */
    data class Steps(val state: AgentSecurityState, val offerApproval: Boolean) : PromptCodeEntry

    data object Paste : PromptCodeEntry

    /** The scanner is open: no prompt opens until its result is in. */
    data object Scanning : PromptCodeEntry
}

data class EnrolmentPromptUiState(
    /** The computers of the open prompt, the same ones while it is open. Null: no prompt shows. */
    val prompt: List<PromptComputer>? = null,
    val codeEntry: PromptCodeEntry? = null,
    val enrol: EnrolDialogState = EnrolDialogState.Hidden,
)

/**
 * The prompt "Encrypt this device" for the whole app: one instance, so at
 * most one prompt shows. It opens only while [setAllowed] says that a home
 * screen shows with no other flow on it. Every way out names the computers
 * of the prompt as asked.
 */
@HiltViewModel
class EnrolmentPromptViewModel @Inject constructor(
    private val enrolmentPrompt: EnrolmentPrompt,
    enrolment: SecureChannelEnrolment,
) : ViewModel() {
    private val enrolFlow = EnrolmentFlow(enrolment, viewModelScope)
    private val allowed = MutableStateFlow(false)
    private val prompt = MutableStateFlow<List<PromptComputer>?>(null)
    private val codeEntry = MutableStateFlow<PromptCodeEntry?>(null)

    // The agents of the last answer, until the candidates leave them out:
    // the asked set is written off the main thread, and an older list of
    // candidates must not open the prompt again in the meantime.
    private val answered = MutableStateFlow<Set<String>>(emptySet())

    val uiState: StateFlow<EnrolmentPromptUiState> =
        combine(prompt, codeEntry, enrolFlow.state) { prompt, entry, enrol ->
            EnrolmentPromptUiState(prompt, entry, enrol)
        }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), EnrolmentPromptUiState())

    init {
        viewModelScope.launch {
            combine(
                enrolmentPrompt.candidates,
                allowed,
                answered,
                codeEntry,
                enrolFlow.state,
            ) { candidates, allowed, answered, entry, enrol ->
                Gate(candidates, allowed, answered, busy = entry != null || enrol != EnrolDialogState.Hidden)
            }.collect { decide(it) }
        }
    }

    private class Gate(
        val candidates: List<PromptComputer>,
        val allowed: Boolean,
        val answered: Set<String>,
        val busy: Boolean,
    )

    private fun decide(gate: Gate) {
        if (gate.answered.isNotEmpty() && gate.candidates.none { it.agentId in gate.answered }) {
            answered.value = emptySet()
        }
        if (!gate.allowed) {
            // Not answered: it shows again on the next home screen.
            prompt.value = null
            return
        }
        prompt.value?.let { named ->
            // A strict mode hint can come after the prompt opened: it moves its computer to the other group.
            val current = gate.candidates.associateBy { it.agentId }
            prompt.value = named.map { computer ->
                current[computer.agentId]?.let { computer.copy(strict = it.strict) } ?: computer
            }
            return
        }
        if (gate.busy) return
        val open = gate.candidates.filter { it.agentId !in gate.answered }
        if (open.isNotEmpty()) prompt.value = open
    }

    /** True only while a home screen shows and no pairing, enrolment or approval flow is on it. */
    fun setAllowed(value: Boolean) {
        allowed.value = value
    }

    /** "Approve from your phone": the caller opens the approval code of this device. */
    fun approve() {
        answer()
    }

    /** "Not now", and every dismissal. */
    fun notNow() {
        answer()
    }

    /**
     * "Use a code from the computer": the steps of the one computer, or the
     * general code entry for several, because an enrolment code names its
     * computer.
     */
    fun useCode() {
        val named = answer() ?: return
        val single = named.singleOrNull()
        codeEntry.value = PromptCodeEntry.Steps(
            state = if (single?.strict == true) AgentSecurityState.StrictMode else AgentSecurityState.NotEncrypted,
            offerApproval = single != null,
        )
    }

    fun pasteCode() {
        codeEntry.value = PromptCodeEntry.Paste
    }

    fun startScan() {
        codeEntry.value = PromptCodeEntry.Scanning
    }

    fun closeCodeEntry() {
        codeEntry.value = null
    }

    /** A code from the computer: an enrolment code enrols this device; a new computer is paired in My Agents. */
    fun onScanResult(result: Result<ParsedQrPairingPayload>) {
        // The enrolment starts before the code entry closes, so that no prompt opens in between.
        result.fold(
            onSuccess = { code ->
                if (code.isEnrolmentCode) {
                    enrolFlow.startFromCode(code)
                } else {
                    enrolFlow.fail(SecureChannelCopy.PAIRING_CODE_HERE)
                }
            },
            onFailure = { error ->
                if (error !is ScanCancelled) enrolFlow.fail(error.message ?: SecureChannelCopy.SCAN_FAILED)
            },
        )
        codeEntry.value = null
    }

    fun onPastedText(text: String) {
        val code = parsePairingCode(text.trim())
        onScanResult(if (code != null) Result.success(code) else Result.failure(IllegalArgumentException(NOT_A_CODE)))
    }

    fun confirmReplace() = enrolFlow.confirmReplace()

    fun dismissEnrol() = enrolFlow.dismiss()

    private fun answer(): List<PromptComputer>? {
        val named = prompt.value ?: return null
        val agentIds = named.mapTo(HashSet()) { it.agentId }
        answered.update { it + agentIds }
        prompt.value = null
        viewModelScope.launch { enrolmentPrompt.markAsked(agentIds) }
        return named
    }
}
