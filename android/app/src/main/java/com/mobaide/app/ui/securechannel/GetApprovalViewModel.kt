package com.mobaide.app.ui.securechannel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.securechannel.ApprovalPin
import com.mobaide.app.data.securechannel.ApprovalPoll
import com.mobaide.app.data.securechannel.ApprovalRequest
import com.mobaide.app.data.securechannel.ApprovalStart
import com.mobaide.app.data.securechannel.LINK_ORDER_QUEUED
import com.mobaide.app.data.securechannel.LINK_ORDER_TICKET
import com.mobaide.app.data.securechannel.LinkedAgents
import com.mobaide.app.data.securechannel.PendingApproval
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Job
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

sealed interface GetApprovalUiState {
    data object Starting : GetApprovalUiState

    /** [code] holds the link secret: it goes to the QR and to the Copy button only. */
    class Showing(val code: String, val secondsLeft: Long) : GetApprovalUiState {
        override fun toString(): String = "Showing($secondsLeft)"
    }

    data object Checking : GetApprovalUiState

    /** A different key is pinned for a computer of the approval: the user decides. */
    data class ConfirmReplace(
        val agentName: String,
        val savedFingerprint: String,
        val newFingerprint: String,
    ) : GetApprovalUiState

    /**
     * [computers] got a key and took the approval. For [carried] computers
     * this device holds an approval ticket: it connects when such a computer
     * is online, and the computer can still refuse the ticket, so they are
     * not in [computers]. [waiting] got a key, but the approval still waits
     * in the queue of the approving device.
     * [shared] is the number of computers in the approval. [error] tells why a
     * key could not be saved.
     */
    data class Done(
        val computers: Int,
        val shared: Int,
        val approverName: String,
        val waiting: Int,
        val error: String? = null,
        val carried: Int = 0,
    ) : GetApprovalUiState

    data object Expired : GetApprovalUiState

    /** The sealed value did not open or broke a rule. Nothing was pinned. */
    data object NotChecked : GetApprovalUiState

    data class Failed(val message: String) : GetApprovalUiState
}

/**
 * "Approve from another device" on the new device: show the approval code,
 * wait for the approval, and pin the keys and store the tickets that it brings. The relay must be
 * asked every 2 seconds (PROTOCOL.md, "Secure channel device approval"): no
 * event tells that a link is ready.
 */
@HiltViewModel
class GetApprovalViewModel @Inject constructor(
    private val request: ApprovalRequest,
    private val agentRepository: AgentRepository,
) : ViewModel() {
    private val _state = MutableStateFlow<GetApprovalUiState>(GetApprovalUiState.Starting)
    val state: StateFlow<GetApprovalUiState> = _state.asStateFlow()

    private var pending: PendingApproval? = null
    private var job: Job? = null
    private var replaceAnswer: CompletableDeferred<Boolean>? = null

    internal var nowMs: () -> Long = System::currentTimeMillis

    init {
        start()
    }

    /** Starts a link and shows its code. Also "Make a new code": the old link ends first. */
    fun start() {
        job?.cancel()
        dropLink()
        _state.value = GetApprovalUiState.Starting
        job = viewModelScope.launch {
            when (val started = request.start()) {
                is ApprovalStart.Failed -> _state.value = GetApprovalUiState.Failed(started.message)
                is ApprovalStart.Started -> {
                    pending = started.pending
                    waitForApproval(started.pending)
                }
            }
        }
    }

    /** The answer to [GetApprovalUiState.ConfirmReplace]. */
    fun answerReplace(replace: Boolean) {
        replaceAnswer?.complete(replace)
    }

    /** Cancel: the link ends at the relay. */
    fun cancel() {
        job?.cancel()
        replaceAnswer?.complete(false)
        dropLink()
    }

    override fun onCleared() {
        super.onCleared()
        replaceAnswer?.complete(false)
        dropLink()
    }

    private fun dropLink() {
        pending?.let(request::cancel)
        pending = null
    }

    private suspend fun waitForApproval(link: PendingApproval) = coroutineScope {
        val ticker = launch {
            while (true) {
                _state.value = GetApprovalUiState.Showing(link.code, ((link.expiresAtMs - nowMs()) / 1000L).coerceAtLeast(0))
                delay(TICK_MS)
            }
        }
        while (true) {
            delay(POLL_MS)
            val poll = request.poll(link)
            // The relay ends the link: past its end (and a clock skew), stop asking.
            val over = nowMs() > link.expiresAtMs + EXPIRY_GRACE_MS
            when {
                poll is ApprovalPoll.Ready -> {
                    ticker.cancel()
                    apply(link, poll.linked)
                    return@coroutineScope
                }
                poll == ApprovalPoll.Invalid -> {
                    ticker.cancel()
                    finish(link)
                    _state.value = GetApprovalUiState.NotChecked
                    return@coroutineScope
                }
                poll == ApprovalPoll.Expired || over -> {
                    ticker.cancel()
                    finish(link)
                    _state.value = GetApprovalUiState.Expired
                    return@coroutineScope
                }
                else -> Unit
            }
        }
    }

    private suspend fun apply(link: PendingApproval, linked: LinkedAgents) {
        _state.value = GetApprovalUiState.Checking
        val names = agentRepository.observeAgents().value.associate { it.agent_id to it.name }
        var computers = 0
        var waiting = 0
        var carried = 0
        var error: String? = null
        for (agent in linked.agents) {
            var result = request.pin(link, agent, linked.approvedByName, replace = false)
            if (result is ApprovalPin.ConfirmReplace) {
                val answer = CompletableDeferred<Boolean>()
                replaceAnswer = answer
                _state.value = GetApprovalUiState.ConfirmReplace(
                    agentName = names[agent.agentId] ?: agent.agentId,
                    savedFingerprint = result.savedFingerprint,
                    newFingerprint = result.newFingerprint,
                )
                val replace = answer.await()
                replaceAnswer = null
                _state.value = GetApprovalUiState.Checking
                if (!replace) continue
                result = request.pin(link, agent, linked.approvedByName, replace = true)
            }
            when (result) {
                ApprovalPin.Pinned, ApprovalPin.Same -> when (agent.order) {
                    LINK_ORDER_QUEUED -> {
                        request.markWaiting(link, agent.agentId, linked.approvedByName)
                        waiting++
                    }
                    // The ticket was stored with the pin: this device brings it to the computer.
                    LINK_ORDER_TICKET -> carried++
                    else -> {
                        if (result == ApprovalPin.Same) request.forgetFaults(link, agent.agentId)
                        computers++
                    }
                }
                is ApprovalPin.Failed -> error = result.message
                is ApprovalPin.ConfirmReplace -> Unit
            }
        }
        finish(link)
        request.refreshComputers()
        _state.value = GetApprovalUiState.Done(
            computers = computers,
            shared = linked.agents.size,
            approverName = linked.approvedByName,
            waiting = waiting,
            error = error,
            carried = carried,
        )
    }

    private suspend fun finish(link: PendingApproval) {
        if (pending === link) pending = null
        request.close(link)
    }

    private companion object {
        const val POLL_MS = 2_000L
        const val TICK_MS = 1_000L
        const val EXPIRY_GRACE_MS = 60_000L
    }
}
