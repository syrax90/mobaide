package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.events.AgentEvent
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.AgentSettingsResponse
import com.mobaide.app.data.network.dto.AntigravityKeySaveResponse
import com.mobaide.app.data.network.dto.antigravityKeyCapability
import com.mobaide.app.data.network.dto.continueInterruptedChatsCapability
import com.mobaide.app.data.network.dto.keepAwakeCapability
import com.mobaide.app.data.network.dto.previewsSettingCapability
import com.mobaide.app.data.network.dto.previewsStrictCapability
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.util.concurrent.atomic.AtomicLong

/** What the connected agent's version says about the "Allow previews" switch. */
data class PreviewsSettingSupport(
    val offered: Boolean,
    /** The switch also works in strict mode; without it previews stay off there. */
    val strictOptIn: Boolean,
)

/**
 * The connected agent's own settings. Reconciled by `agent_settings.changed`,
 * a full snapshot the agent also republishes on every events-channel connect,
 * so an agent switch needs no REST refresh; leaving the connected state
 * clears it.
 */
class AgentSettingsRepository(
    private val restApi: RestApi,
    eventBus: AgentEventBus,
    sessionManager: SessionManager,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val _settings = MutableStateFlow<AgentSettingsResponse?>(null)
    val settings: StateFlow<AgentSettingsResponse?> = _settings.asStateFlow()

    /** Bumped by every `agent_settings.changed`, so an older answer never overwrites one. */
    private val events = AtomicLong()

    init {
        scope.launch {
            eventBus.stream<AgentEvent.AgentSettingsChanged>().collect {
                events.incrementAndGet()
                _settings.value = it.settings
            }
        }
        scope.launch {
            sessionManager.authState.collect { state ->
                if (state != SessionManager.AuthState.FullyConnected) _settings.value = null
            }
        }
    }

    /** `capabilities.agent_settings.keep_awake` of the connected agent. */
    suspend fun keepAwakeSupported(): Boolean = restApi.getAgentVersion().keepAwakeCapability()

    /** The agent can hold a Gemini API key for Antigravity, and has the CLI. */
    suspend fun antigravityKeySupported(): Boolean = restApi.getAgentVersion().antigravityKeyCapability()

    suspend fun continueInterruptedChatsSupported(): Boolean =
        restApi.getAgentVersion().continueInterruptedChatsCapability()

    suspend fun previewsSettingSupport(): PreviewsSettingSupport {
        val version = restApi.getAgentVersion()
        return PreviewsSettingSupport(version.previewsSettingCapability(), version.previewsStrictCapability())
    }

    /** A snapshot that arrived while this request was in flight is newer and wins. */
    suspend fun refresh(): AgentSettingsResponse {
        val before = events.get()
        val answer = restApi.getAgentSettings()
        if (events.get() == before) _settings.value = answer
        return answer
    }

    /** Applied on the agent before it answers, for every client of it. */
    suspend fun setKeepAwake(enabled: Boolean): AgentSettingsResponse {
        val before = events.get()
        val answer = restApi.setKeepAwake(enabled)
        if (events.get() == before) _settings.value = answer
        return answer
    }

    /** Whether a chat whose turn a restart of the agent cut continues by itself. */
    suspend fun setContinueInterruptedChats(enabled: Boolean): AgentSettingsResponse {
        val before = events.get()
        val answer = restApi.setContinueInterruptedChats(enabled)
        if (events.get() == before) _settings.value = answer
        return answer
    }

    /**
     * Turning previews off closes every preview of the agent. In strict mode the
     * agent allows them only with [acceptUnencrypted], after the user said so.
     */
    suspend fun setPreviewsAllowed(allowed: Boolean, acceptUnencrypted: Boolean = false): AgentSettingsResponse {
        val before = events.get()
        val answer = restApi.setPreviewsAllowed(allowed, acceptUnencrypted)
        if (events.get() == before) _settings.value = answer
        return answer
    }

    suspend fun saveAntigravityKey(apiKey: String): AntigravityKeySaveResponse {
        val before = events.get()
        val answer = restApi.saveAntigravityKey(apiKey)
        if (events.get() == before) _settings.value = answer.settings()
        return answer
    }

    suspend fun removeAntigravityKey(): AgentSettingsResponse {
        val before = events.get()
        val answer = restApi.removeAntigravityKey()
        if (events.get() == before) _settings.value = answer
        return answer
    }

    suspend fun setAntigravityUseFor(useFor: List<String>): AgentSettingsResponse {
        val before = events.get()
        val answer = restApi.setAntigravityUseFor(useFor)
        if (events.get() == before) _settings.value = answer
        return answer
    }
}
