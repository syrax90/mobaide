package com.mobaide.app.ui.settings

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.dto.PreviewsChangedPayload
import com.mobaide.app.data.network.dto.PreviewsResponse
import com.mobaide.app.data.network.dto.SessionResponse
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AgentSettingsRepository
import com.mobaide.app.data.repository.PreviewRepository
import com.mobaide.app.data.repository.PreviewsSettingSupport
import com.mobaide.app.data.repository.SessionRepository
import com.mobaide.app.ui.preview.PreviewCopy
import com.mobaide.app.ui.sessions.sessionDialogLabel
import com.mobaide.app.ui.voice.DEFAULT_AGENT_NAME
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import javax.inject.Inject

enum class PreviewsSaveError { None, Failed, SecureChannelRequired }

/**
 * One open preview. [session] names the session that opened it, or says that
 * it is closed; null while the agent has not sent its session list.
 */
data class OpenPreviewRow(val id: String, val port: Int, val session: String?, val openedAt: String)

/** What the section shows under the switch. */
sealed interface OpenPreviewsContent {
    /** Not read yet, or the switch itself says that previews are off. */
    data object Hidden : OpenPreviewsContent
    data object Unreachable : OpenPreviewsContent
    data object Strict : OpenPreviewsContent
    data object RelayUnsupported : OpenPreviewsContent
    data class Open(val rows: List<OpenPreviewRow>) : OpenPreviewsContent
}

data class PreviewsSettingUiState(
    val agentName: String = DEFAULT_AGENT_NAME,
    /** The agent has the switch (`capabilities.agent_settings.previews`) and has sent its value. */
    val visible: Boolean = false,
    val allowed: Boolean = false,
    /** The switch also works in strict mode, where it has its own value. */
    val strictOptIn: Boolean = false,
    /** The value being saved: the box shows it until the agent answers. */
    val saving: Boolean? = null,
    /** The agent is in strict mode: nothing is saved until the user accepts that previews are not encrypted. */
    val asking: Boolean = false,
    val saveError: PreviewsSaveError = PreviewsSaveError.None,
    val open: OpenPreviewsContent = OpenPreviewsContent.Hidden,
    /** The preview that is closing; every Stop waits for it. */
    val stoppingId: String? = null,
    val stopError: String? = null,
)

/** The state of the open previews that only this screen holds. */
private data class StopState(
    val stoppingId: String? = null,
    /** The preview that [error] is about: the error goes when the preview does. */
    val errorId: String? = null,
    val error: String? = null,
    val listFailed: Boolean = false,
)

private data class Save(
    val value: Boolean? = null,
    val asking: Boolean = false,
    val error: PreviewsSaveError = PreviewsSaveError.None,
)

/**
 * "Allow previews" for the connected agent, and its open previews with Stop.
 * The value lives in [AgentSettingsRepository], which `agent_settings.changed`
 * keeps fresh ([KeepAwakeViewModel] reads the settings on the same screen), and
 * the open previews in [PreviewRepository], which `previews.changed` keeps fresh.
 */
@HiltViewModel
class PreviewsSettingViewModel @Inject constructor(
    private val repository: AgentSettingsRepository,
    private val previewRepository: PreviewRepository,
    sessionRepository: SessionRepository,
    agentRepository: AgentRepository,
    tokenStore: TokenStore,
) : ViewModel() {
    private val agentKey: String? = tokenStore.getAgentId()
    private val support = MutableStateFlow(PreviewsSettingSupport(offered = false, strictOptIn = false))
    private val save = MutableStateFlow(Save())
    private val stop = MutableStateFlow(StopState())
    private var probe: Job? = null

    private val agentName = agentRepository.observeAgents().map { agents ->
        agents.firstOrNull { it.agent_id == agentKey }?.name ?: DEFAULT_AGENT_NAME
    }

    private val switch: Flow<PreviewsSettingUiState> = combine(
        support,
        repository.settings,
        agentName,
        save,
    ) { support, settings, name, pending ->
        val previews = settings?.previews
        PreviewsSettingUiState(
            agentName = name,
            visible = support.offered && previews != null,
            allowed = previews?.allowed == true,
            strictOptIn = support.strictOptIn,
            saving = pending.value,
            asking = pending.asking,
            saveError = pending.error,
        )
    }

    /** Null until the agent sent its session list. */
    private val sessions: Flow<List<SessionResponse>?> = combine(
        sessionRepository.observeSessionList(),
        sessionRepository.observeSessionsSynced(),
    ) { list, synced -> list.takeIf { synced } }

    val uiState: StateFlow<PreviewsSettingUiState> = combine(
        switch,
        previewRepository.state,
        sessions,
        stop,
    ) { state, previews, sessionList, stopState ->
        state.copy(
            open = contentOf(
                previews,
                sessionList,
                stopState.listFailed,
                strictSwitchOff = state.strictOptIn && !state.allowed,
            ),
            stoppingId = stopState.stoppingId,
            stopError = stopState.error.takeIf { previews?.grants.orEmpty().any { it.id == stopState.errorId } },
        )
    }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), PreviewsSettingUiState())

    init {
        refresh()
    }

    /**
     * Asks the agent again until it offers everything (an agent update can add
     * what is missing), then reads the open previews; the screen calls it each
     * time it comes on screen. A failed probe keeps what is known.
     */
    fun refresh() {
        if (agentKey == null || probe?.isActive == true) return
        probe = viewModelScope.launch {
            if (!support.value.strictOptIn) {
                try {
                    support.value = repository.previewsSettingSupport()
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    // Asked again the next time.
                }
            }
            if (support.value.offered) loadOpenPreviews()
        }
    }

    /** Closes one open preview, whether or not its session still runs. */
    fun stop(row: OpenPreviewRow) {
        if (stop.value.stoppingId != null) return
        stop.update { it.copy(stoppingId = row.id, error = null) }
        viewModelScope.launch {
            try {
                previewRepository.stop(row.id)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val text = if (PreviewCopy.isSecureChannelRequired(e)) {
                    PreviewCopy.SECURE_FIRST_SETTING
                } else {
                    PreviewCopy.stopErrorText(e, row.port)
                }
                stop.update { it.copy(errorId = row.id, error = text) }
            }
            loadOpenPreviews()
            stop.update { it.copy(stoppingId = null) }
        }
    }

    /** This device is encrypted now: a text that asks the user to secure the computer is over. */
    fun onEncrypted() {
        save.update { if (it.error == PreviewsSaveError.SecureChannelRequired) it.copy(error = PreviewsSaveError.None) else it }
        stop.update { if (it.error == PreviewCopy.SECURE_FIRST_SETTING) it.copy(errorId = null, error = null) else it }
    }

    private suspend fun loadOpenPreviews() {
        val failed = try {
            previewRepository.list(sessionId = null)
            false
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            true
        }
        stop.update { it.copy(listFailed = failed) }
    }

    private fun contentOf(
        previews: PreviewsChangedPayload?,
        sessions: List<SessionResponse>?,
        listFailed: Boolean,
        strictSwitchOff: Boolean,
    ): OpenPreviewsContent = when {
        previews == null -> if (listFailed) OpenPreviewsContent.Unreachable else OpenPreviewsContent.Hidden
        !previews.enabled -> when (previews.reason) {
            PreviewsResponse.REASON_PREVIEWS_OFF -> OpenPreviewsContent.Hidden
            PreviewsResponse.REASON_STRICT_MODE ->
                if (strictSwitchOff) OpenPreviewsContent.Hidden else OpenPreviewsContent.Strict
            else -> OpenPreviewsContent.RelayUnsupported
        }
        else -> OpenPreviewsContent.Open(
            previews.grants.map { grant ->
                OpenPreviewRow(
                    id = grant.id,
                    port = grant.port,
                    session = grant.session_id?.let { id -> sessions?.let { sessionName(id, it) } },
                    openedAt = grant.created_at,
                )
            },
        )
    }

    private fun sessionName(id: String, sessions: List<SessionResponse>): String {
        val session = sessions.firstOrNull { it.session_id == id } ?: return PreviewCopy.SESSION_CLOSED
        return sessionDialogLabel(session, emptyMap())
    }

    fun setAllowed(allowed: Boolean) {
        if (save.value.value != null) return
        send(allowed, acceptUnencrypted = false)
    }

    fun confirmConsent() {
        if (save.value.asking) send(allowed = true, acceptUnencrypted = true)
    }

    fun dismissConsent() {
        if (save.value.asking) save.value = Save()
    }

    private fun send(allowed: Boolean, acceptUnencrypted: Boolean) {
        save.value = Save(value = allowed)
        viewModelScope.launch {
            save.value = try {
                repository.setPreviewsAllowed(allowed, acceptUnencrypted)
                Save()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                when {
                    !acceptUnencrypted && PreviewCopy.isConsentRequired(e) -> Save(value = allowed, asking = true)
                    PreviewCopy.isSecureChannelRequired(e) -> Save(error = PreviewsSaveError.SecureChannelRequired)
                    else -> Save(error = PreviewsSaveError.Failed)
                }
            }
        }
    }
}
