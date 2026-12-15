package com.mobaide.app.ui.settings

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AgentSettingsRepository
import com.mobaide.app.ui.preview.PreviewCopy
import com.mobaide.app.ui.voice.DEFAULT_AGENT_NAME
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import javax.inject.Inject

enum class PreviewsSaveError { None, Failed, SecureChannelRequired }

data class PreviewsSettingUiState(
    val agentName: String = DEFAULT_AGENT_NAME,
    /** The agent has the switch (`capabilities.agent_settings.previews`) and has sent its value. */
    val visible: Boolean = false,
    val allowed: Boolean = false,
    /** The value being saved: the box shows it until the agent answers. */
    val saving: Boolean? = null,
    val saveError: PreviewsSaveError = PreviewsSaveError.None,
)

/**
 * "Allow previews" for the connected agent. The value lives in
 * [AgentSettingsRepository], which `agent_settings.changed` keeps fresh;
 * [KeepAwakeViewModel] reads the settings on the same screen.
 */
@HiltViewModel
class PreviewsSettingViewModel @Inject constructor(
    private val repository: AgentSettingsRepository,
    agentRepository: AgentRepository,
    tokenStore: TokenStore,
) : ViewModel() {
    private val agentKey: String? = tokenStore.getAgentId()
    private val supported = MutableStateFlow(false)
    private val saving = MutableStateFlow<Boolean?>(null)
    private val saveError = MutableStateFlow(PreviewsSaveError.None)
    private var probe: Job? = null

    private val agentName = agentRepository.observeAgents().map { agents ->
        agents.firstOrNull { it.agent_id == agentKey }?.name ?: DEFAULT_AGENT_NAME
    }

    val uiState: StateFlow<PreviewsSettingUiState> = combine(
        supported,
        repository.settings,
        agentName,
        saving,
        saveError,
    ) { isSupported, settings, name, pending, error ->
        val previews = settings?.previews
        PreviewsSettingUiState(
            agentName = name,
            visible = isSupported && previews != null,
            allowed = previews?.allowed == true,
            saving = pending,
            saveError = error,
        )
    }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), PreviewsSettingUiState())

    init {
        refresh()
    }

    /** Asks the agent again until it says it has the switch; the screen calls it each time it comes on screen. */
    fun refresh() {
        if (agentKey == null || supported.value || probe?.isActive == true) return
        probe = viewModelScope.launch {
            supported.value = try {
                repository.previewsSettingSupported()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                false
            }
        }
    }

    fun setAllowed(allowed: Boolean) {
        if (saving.value != null) return
        saving.value = allowed
        saveError.value = PreviewsSaveError.None
        viewModelScope.launch {
            try {
                repository.setPreviewsAllowed(allowed)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                saveError.value = if (PreviewCopy.isSecureChannelRequired(e)) {
                    PreviewsSaveError.SecureChannelRequired
                } else {
                    PreviewsSaveError.Failed
                }
            } finally {
                saving.value = null
            }
        }
    }
}
