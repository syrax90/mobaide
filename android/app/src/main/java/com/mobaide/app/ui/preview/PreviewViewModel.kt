package com.mobaide.app.ui.preview

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.PreviewCandidate
import com.mobaide.app.data.network.dto.PreviewGrant
import com.mobaide.app.data.network.dto.PreviewsResponse
import com.mobaide.app.data.repository.PreviewRepository
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.onStart
import kotlinx.coroutines.flow.receiveAsFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.transformLatest
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import javax.inject.Inject

/** What the Preview sheet shows. */
sealed interface PreviewSheetContent {
    data object Checking : PreviewSheetContent

    /** The agent did not answer. */
    data object Unreachable : PreviewSheetContent

    /** The agent predates previews (no `capabilities.preview`). */
    data object Outdated : PreviewSheetContent

    /** Strict mode without the user's consent to previews; an older agent cannot take one ([canAllow] false). */
    data class Strict(val canAllow: Boolean) : PreviewSheetContent

    /** "Allow previews" is off on the computer. */
    data object Off : PreviewSheetContent

    /** The agent says the relay does not offer previews, or gives a reason this build does not know. */
    data object RelayUnsupported : PreviewSheetContent

    data class Ready(
        val candidates: List<PreviewCandidate>,
        val grants: List<PreviewGrant>,
    ) : PreviewSheetContent
}

/** A tapped chat link that points at a dev server: Open preview or Open link. */
data class PendingPreviewLink(val url: String, val link: PreviewLink)

data class PreviewUiState(
    /** The relay offers previews: the session's ⋯ menu shows "Preview…". */
    val menuVisible: Boolean = false,
    /** Chat links to a loopback port offer "Open preview". */
    val linksOffered: Boolean = false,
    val sheetOpen: Boolean = false,
    val content: PreviewSheetContent = PreviewSheetContent.Checking,
    /** The port whose preview is opening; every Open waits for it. */
    val openingPort: Int? = null,
    val stoppingGrant: String? = null,
    val error: String? = null,
    /** [error] is the computer's refusal of a device that is not encrypted: the way out is to secure this one. */
    val secureFirst: Boolean = false,
    val portError: String? = null,
    val link: PendingPreviewLink? = null,
)

sealed interface PreviewEvent {
    /** A one-time launch link: open it in the browser, never in the app. */
    class OpenUrl(val url: String) : PreviewEvent {
        override fun toString() = "OpenUrl(<redacted>)"
    }

    data object OpenAgentSettings : PreviewEvent
}

private enum class AgentSupport { Checking, Unreachable, No, Yes }

private data class Failure(val text: String, val secureFirst: Boolean)

/** The parts of [PreviewUiState] that only this screen holds. */
private data class Local(
    val sheetOpen: Boolean = false,
    val openingPort: Int? = null,
    val stoppingGrant: String? = null,
    val failure: Failure? = null,
    val portError: String? = null,
    val link: PendingPreviewLink? = null,
    /** The port hints of the last answer; null before the first one. */
    val candidates: List<PreviewCandidate>? = null,
    val listFailed: Boolean = false,
)

/**
 * Dev-server previews for one session screen (chat or terminal). The grants
 * live in [PreviewRepository], which `previews.changed` keeps fresh; the port
 * hints of the session have no event, so they are read again every 5 s while
 * the sheet is open, and only then.
 */
@OptIn(ExperimentalCoroutinesApi::class)
@HiltViewModel
class PreviewViewModel @Inject constructor(
    savedStateHandle: SavedStateHandle,
    private val repository: PreviewRepository,
    tokenStore: TokenStore,
) : ViewModel() {
    private val sessionId: String? = savedStateHandle["sessionId"]
    private val agentId: String? = tokenStore.getAgentId()

    private val relay = MutableStateFlow<Boolean?>(null)
    private val agent = MutableStateFlow(AgentSupport.Checking)
    private val strictOptIn = MutableStateFlow(false)
    private val local = MutableStateFlow(Local())
    private var probe: Job? = null
    private val _events = Channel<PreviewEvent>(Channel.BUFFERED)
    val events: Flow<PreviewEvent> = _events.receiveAsFlow()

    private val sheetPoll: Flow<Unit> =
        combine(local.map { it.sheetOpen }, agent) { open, support -> open && support == AgentSupport.Yes }
            .distinctUntilChanged()
            .transformLatest { active ->
                while (active) {
                    loadList()
                    delay(SHEET_POLL_MS)
                }
                emit(Unit)
            }
            .onStart { emit(Unit) }

    val uiState: StateFlow<PreviewUiState> = combine(
        combine(relay, agent, strictOptIn, ::Triple),
        repository.state,
        local,
        sheetPoll,
    ) { (relaySupport, agentSupport, canAllowStrict), snapshot, l, _ ->
        PreviewUiState(
            menuVisible = relaySupport == true,
            linksOffered = relaySupport == true && agentSupport == AgentSupport.Yes &&
                snapshot?.reason != PreviewsResponse.REASON_STRICT_MODE,
            sheetOpen = l.sheetOpen,
            content = when {
                agentSupport == AgentSupport.Checking -> PreviewSheetContent.Checking
                agentSupport == AgentSupport.Unreachable -> PreviewSheetContent.Unreachable
                agentSupport == AgentSupport.No -> PreviewSheetContent.Outdated
                snapshot != null && !snapshot.enabled -> when (snapshot.reason) {
                    PreviewsResponse.REASON_PREVIEWS_OFF -> PreviewSheetContent.Off
                    PreviewsResponse.REASON_STRICT_MODE -> PreviewSheetContent.Strict(canAllowStrict)
                    else -> PreviewSheetContent.RelayUnsupported
                }
                snapshot == null || l.candidates == null ->
                    if (l.listFailed) PreviewSheetContent.Unreachable else PreviewSheetContent.Checking
                else -> PreviewSheetContent.Ready(l.candidates, snapshot.grants)
            },
            openingPort = l.openingPort,
            stoppingGrant = l.stoppingGrant,
            error = l.failure?.text,
            secureFirst = l.failure?.secureFirst == true,
            portError = l.portError,
            link = l.link,
        )
    }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), PreviewUiState())

    init {
        refresh()
    }

    /** Asks the relay and the agent again until both offer everything; the screen calls it each time it comes on screen. */
    fun refresh() {
        if (agentId == null || probe?.isActive == true) return
        val known = relay.value == true && agent.value == AgentSupport.Yes && strictOptIn.value
        if (known && repository.state.value != null) return
        probe = viewModelScope.launch {
            val relaySupport = attempt { repository.relaySupported() }
            relay.value = relaySupport
            if (relaySupport != true) return@launch
            if (agent.value != AgentSupport.Yes) agent.value = AgentSupport.Checking
            val support = attempt { repository.agentSupport() }
            if (support == null) {
                if (agent.value != AgentSupport.Yes) agent.value = AgentSupport.Unreachable
                return@launch
            }
            strictOptIn.value = support.strictOptIn
            // The snapshot of the connect comes before this screen creates the repository.
            if (support.offered && repository.state.value == null) attempt { repository.list(sessionId) }
            agent.value = if (support.offered) AgentSupport.Yes else AgentSupport.No
        }
    }

    fun openSheet() {
        local.update {
            it.copy(sheetOpen = true, failure = null, portError = null, candidates = null, listFailed = false)
        }
        refresh()
    }

    fun closeSheet() {
        local.update { it.copy(sheetOpen = false, failure = null, portError = null) }
    }

    /** The Retry of the unreachable state: the agent probe, then the list. */
    fun retry() {
        local.update { it.copy(listFailed = false) }
        if (agent.value == AgentSupport.Yes) viewModelScope.launch { loadList() } else refresh()
    }

    fun openAgentSettings() {
        closeSheet()
        _events.trySend(PreviewEvent.OpenAgentSettings)
    }

    /** The "Another port…" field: checked here, so the agent never sees a port out of range. */
    fun openTypedPort(text: String) {
        val port = PreviewLinks.parsePort(text)
        if (port == null) {
            local.update { it.copy(portError = PreviewCopy.PORT_OUT_OF_RANGE) }
            return
        }
        open(port, null)
    }

    fun clearPortError() {
        local.update { it.copy(portError = null) }
    }

    /**
     * Makes (or reuses) the grant for [port], asks the relay for a launch link
     * and hands it to the browser. A tapped chat link closes when it opens.
     */
    fun open(port: Int, path: String?) {
        if (local.value.openingPort != null) return
        local.update { it.copy(openingPort = port, failure = null, portError = null) }
        viewModelScope.launch {
            try {
                val url = repository.launchUrl(port, sessionId, path)
                _events.send(PreviewEvent.OpenUrl(url))
                local.update { it.copy(link = null) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                local.update { it.copy(failure = failure(e, port)) }
            } finally {
                local.update { it.copy(openingPort = null) }
            }
        }
    }

    fun stop(grant: PreviewGrant) {
        if (local.value.stoppingGrant != null) return
        local.update { it.copy(stoppingGrant = grant.id, failure = null) }
        viewModelScope.launch {
            try {
                repository.stop(grant.id)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                local.update { it.copy(failure = stopFailure(e, grant.port)) }
            } finally {
                local.update { it.copy(stoppingGrant = null) }
            }
            loadList()
        }
    }

    /** A tapped chat link: true when it points at a dev server and this screen offers previews. */
    fun onLink(url: String): Boolean {
        if (!uiState.value.linksOffered) return false
        val link = PreviewLinks.match(url) ?: return false
        local.update { it.copy(link = PendingPreviewLink(url, link), failure = null) }
        return true
    }

    fun openLinkPreview() {
        val pending = local.value.link ?: return
        open(pending.link.port, pending.link.path)
    }

    fun dismissLink() {
        if (local.value.openingPort != null) return
        local.update { it.copy(link = null, failure = null) }
    }

    private fun failure(error: Exception, port: Int) =
        Failure(PreviewCopy.errorText(error, port), PreviewCopy.isSecureChannelRequired(error))

    private fun stopFailure(error: Exception, port: Int): Failure? =
        if (PreviewCopy.isSecureChannelRequired(error)) {
            failure(error, port)
        } else {
            PreviewCopy.stopErrorText(error, port)?.let { Failure(it, secureFirst = false) }
        }

    private suspend fun loadList() {
        try {
            val answer = repository.list(sessionId)
            local.update { it.copy(candidates = answer.candidates, listFailed = false) }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            local.update { it.copy(listFailed = true) }
        }
    }

    private suspend fun <T> attempt(block: suspend () -> T): T? = try {
        block()
    } catch (e: CancellationException) {
        throw e
    } catch (_: Exception) {
        null
    }

    private companion object {
        const val SHEET_POLL_MS = 5_000L
    }
}
