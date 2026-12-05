package com.mobaide.app.ui.settings

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.network.dto.AntigravityKeySettings
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.repository.AgentSettingsRepository
import com.mobaide.app.data.repository.extractDetail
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
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonPrimitive
import javax.inject.Inject

/** What the Antigravity section is doing; the key itself is never held here. */
data class AntigravityKeyActivity(
    val formOpen: Boolean = false,
    val savingKey: Boolean = false,
    val confirmRemove: Boolean = false,
    val removing: Boolean = false,
    /** The switch set being saved: the switches show it until the agent answers. */
    val savingUseFor: Set<String>? = null,
    val error: String? = null,
    /** The agent's note after a save, such as a key saved without a check. */
    val note: String? = null,
)

data class AntigravityKeyUiState(
    val agentName: String = DEFAULT_AGENT_NAME,
    /** Null hides the section: no capability, no CLI, or no answer yet. */
    val settings: AntigravityKeySettings? = null,
    val activity: AntigravityKeyActivity = AntigravityKeyActivity(),
) {
    val busy: Boolean
        get() = activity.savingKey || activity.removing || activity.savingUseFor != null

    fun isOn(useFor: String): Boolean =
        useFor in (activity.savingUseFor ?: settings?.use_for.orEmpty().toSet())
}

/**
 * The Gemini API key for Antigravity on the connected agent. The settings live
 * in [AgentSettingsRepository], which `agent_settings.changed` keeps fresh.
 */
@HiltViewModel
class AntigravityKeyViewModel @Inject constructor(
    private val repository: AgentSettingsRepository,
    agentRepository: AgentRepository,
    tokenStore: TokenStore,
) : ViewModel() {
    private val agentKey: String? = tokenStore.getAgentId()
    private val supported = MutableStateFlow(false)
    private val activity = MutableStateFlow(AntigravityKeyActivity())
    private var probe: Job? = null

    private val agentName = agentRepository.observeAgents().map { agents ->
        agents.firstOrNull { it.agent_id == tokenStore.getAgentId() }?.name ?: DEFAULT_AGENT_NAME
    }

    val uiState: StateFlow<AntigravityKeyUiState> = combine(
        supported,
        repository.settings,
        agentName,
        activity,
    ) { isSupported, settings, name, current ->
        AntigravityKeyUiState(
            agentName = name,
            settings = settings?.antigravity?.takeIf { isSupported },
            activity = current,
        )
    }.stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), AntigravityKeyUiState())

    init {
        refresh()
    }

    /** Asks the agent again; the screen calls it each time it comes on screen. */
    fun refresh() {
        if (agentKey == null || probe?.isActive == true) return
        probe = viewModelScope.launch {
            val answer = try {
                repository.antigravityKeySupported()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                return@launch
            }
            supported.value = answer
            if (!answer || repository.settings.value != null) return@launch
            try {
                repository.refresh()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // Keep awake says that the agent did not answer.
            }
        }
    }

    fun openForm() {
        activity.update { it.copy(formOpen = true, error = null, note = null) }
    }

    fun cancelForm() {
        if (activity.value.savingKey) return
        activity.update { it.copy(formOpen = false, error = null) }
    }

    fun saveKey(apiKey: String) {
        val key = apiKey.trim()
        if (key.isEmpty() || uiState.value.busy) return
        activity.update { it.copy(savingKey = true, error = null, note = null) }
        viewModelScope.launch {
            try {
                val answer = repository.saveAntigravityKey(key)
                activity.update { it.copy(formOpen = false, note = answer.note) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                activity.update { it.copy(error = errorText(e)) }
            } finally {
                activity.update { it.copy(savingKey = false) }
            }
        }
    }

    fun askRemove() {
        activity.update { it.copy(confirmRemove = true, error = null, note = null) }
    }

    fun dismissRemove() {
        activity.update { it.copy(confirmRemove = false) }
    }

    fun removeKey() {
        if (uiState.value.busy) return
        activity.update { it.copy(confirmRemove = false, removing = true, formOpen = false, error = null) }
        viewModelScope.launch {
            try {
                repository.removeAntigravityKey()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                activity.update { it.copy(error = errorText(e)) }
            } finally {
                activity.update { it.copy(removing = false) }
            }
        }
    }

    /** Sends the full set of switches that should be on, with [useFor] changed. */
    fun setUseFor(useFor: String, on: Boolean) {
        val state = uiState.value
        val settings = state.settings ?: return
        if (state.busy || !settings.key_saved) return
        val current = settings.use_for.toSet()
        val next = if (on) current + useFor else current - useFor
        activity.update { it.copy(savingUseFor = next, error = null, note = null) }
        viewModelScope.launch {
            try {
                repository.setAntigravityUseFor(next.toList())
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                activity.update { it.copy(error = errorText(e)) }
            } finally {
                activity.update { it.copy(savingUseFor = null) }
            }
        }
    }

    /** The agent's `detail.message`, or keep awake's generic line. Never the exception text: it can echo the body. */
    private fun errorText(e: Exception): String {
        val message = (e as? ApiException)?.let { extractDetail(it.errorBody) as? JsonObject }
            ?.get("message")?.jsonPrimitive?.contentOrNull
            ?.takeIf { it.isNotBlank() }
        return message ?: KeepAwakeCopy.saveFailed(uiState.value.agentName)
    }
}
