package com.mobaide.app.ui.securechannel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.data.securechannel.SecureChannelEnrolment
import com.mobaide.app.data.securechannel.SecureChannelManager
import com.mobaide.app.data.securechannel.stateOf
import com.mobaide.app.ui.agents.CancellationException as ScanCancelled
import com.mobaide.app.ui.agents.ParsedQrPairingPayload
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import javax.inject.Inject

data class AgentSecurityUiState(
    /** Null when no computer is connected, or when its keys or its version are not known yet. */
    val security: AgentSecurityState? = null,
    val enrol: EnrolDialogState = EnrolDialogState.Hidden,
)

/**
 * The secure channel state of the connected computer, for its settings screen
 * and for the notice on the screens that show its connection errors. A scan
 * from here takes an enrolment code only: a new computer is paired in My
 * Agents.
 */
@HiltViewModel
class AgentSecurityViewModel @Inject constructor(
    private val manager: SecureChannelManager,
    agentRepository: AgentRepository,
    enrolment: SecureChannelEnrolment,
    tokenStore: TokenStore,
) : ViewModel() {
    private val agentId: String? = tokenStore.getAgentId()
    private val enrolFlow = EnrolmentFlow(enrolment, viewModelScope)

    /** The key store reads the disk. Tests replace it. */
    internal var io: CoroutineDispatcher = Dispatchers.IO

    val uiState: StateFlow<AgentSecurityUiState> = combine(
        manager.snapshot,
        agentRepository.observeAgents(),
        enrolFlow.state,
    ) { snapshot, agents, enrol ->
        val agent = agents.firstOrNull { it.agent_id == agentId }
        val security = agentId?.takeIf { snapshot.ready }?.let {
            snapshot.stateOf(it, agent?.agent_protocol_version, online = agent?.online ?: true)
        }
        AgentSecurityUiState(
            // The version of a computer that is not in the list yet is not "too old".
            security = security.takeUnless { it == AgentSecurityState.UpdateComputer && agent == null },
            enrol = enrol,
        )
    }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), AgentSecurityUiState())

    fun onScanResult(result: Result<ParsedQrPairingPayload>) {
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
    }

    fun confirmReplace() = enrolFlow.confirmReplace()

    fun dismissEnrol() = enrolFlow.dismiss()

    /** Reads the key store again. The connections open again by themselves when it is readable. */
    fun retryKeys() {
        viewModelScope.launch(io) { manager.retry() }
    }
}
