package com.mobaide.app.ui.settings

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.repository.AgentSettingsRepository
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import javax.inject.Inject

data class ContinueChatsUiState(
    /** The agent has the switch and has sent its value. */
    val visible: Boolean = false,
    val enabled: Boolean = false,
    /** The value being saved: the box shows it until the agent answers. */
    val saving: Boolean? = null,
    /** The agent refused or missed the last change; the box shows its old value. */
    val saveFailed: Boolean = false,
)

/**
 * Whether chats whose turn a restart of the agent cut continue by themselves.
 * The value lives in [AgentSettingsRepository], which `agent_settings.changed`
 * keeps fresh ([KeepAwakeViewModel] reads the settings on the same screen).
 */
@HiltViewModel
class ContinueChatsViewModel @Inject constructor(
    private val repository: AgentSettingsRepository,
    tokenStore: TokenStore,
) : ViewModel() {
    private val agentKey: String? = tokenStore.getAgentId()
    private val offered = MutableStateFlow(false)
    private val saving = MutableStateFlow<Boolean?>(null)
    private val saveFailed = MutableStateFlow(false)
    private var probe: Job? = null

    val uiState: StateFlow<ContinueChatsUiState> = combine(
        offered,
        repository.settings,
        saving,
        saveFailed,
    ) { offered, settings, pending, failed ->
        val setting = settings?.continue_interrupted_chats
        ContinueChatsUiState(
            visible = offered && setting != null,
            enabled = setting?.enabled == true,
            saving = pending,
            saveFailed = failed,
        )
    }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), ContinueChatsUiState())

    init {
        refresh()
    }

    /**
     * Asks the agent until it offers the switch (an agent update can add it);
     * the screen calls it each time it comes on screen.
     */
    fun refresh() {
        if (agentKey == null || offered.value || probe?.isActive == true) return
        probe = viewModelScope.launch {
            try {
                offered.value = repository.continueInterruptedChatsSupported()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // Asked again the next time.
            }
        }
    }

    fun setEnabled(enabled: Boolean) {
        if (saving.value != null) return
        saving.value = enabled
        saveFailed.value = false
        viewModelScope.launch {
            try {
                repository.setContinueInterruptedChats(enabled)
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                saveFailed.value = true
            } finally {
                saving.value = null
            }
        }
    }
}
