package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.events.AgentEvent
import com.mobaide.app.data.events.AgentEventBus
import com.mobaide.app.data.network.PreviewRelayApi
import com.mobaide.app.data.network.RestApi
import com.mobaide.app.data.network.dto.PreviewsChangedPayload
import com.mobaide.app.data.network.dto.PreviewsResponse
import com.mobaide.app.data.network.dto.previewCapability
import com.mobaide.app.data.network.dto.previewsStrictCapability
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong

/** What the connected agent's version says about previews. */
data class AgentPreviewSupport(
    val offered: Boolean,
    /** The user can allow previews in strict mode; without it they stay off there. */
    val strictOptIn: Boolean,
)

/**
 * [state] holds the grants, `enabled` and `reason`: `previews.changed` keeps it
 * fresh, and leaving the connected state clears it. The grant calls are agent
 * calls (the request channel on an enrolled device); the launch call is the relay's own.
 */
class PreviewRepository(
    private val restApi: RestApi,
    private val relayApi: PreviewRelayApi,
    private val tokenStore: TokenStore,
    eventBus: AgentEventBus,
    sessionManager: SessionManager,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val _state = MutableStateFlow<PreviewsChangedPayload?>(null)
    val state: StateFlow<PreviewsChangedPayload?> = _state.asStateFlow()

    /** Bumped by every `previews.changed`, so an older answer never overwrites one. */
    private val events = AtomicLong()

    /** The relay's answer, per relay URL: it moves only with a relay deploy. */
    private val relaySupport = ConcurrentHashMap<String, Boolean>()

    /** Agents with full [AgentPreviewSupport]. Only that is kept: an agent update can add what is missing. */
    private val fullSupport = ConcurrentHashMap.newKeySet<String>()

    init {
        scope.launch {
            eventBus.stream<AgentEvent.PreviewsChanged>().collect {
                events.incrementAndGet()
                _state.value = it.previews
            }
        }
        scope.launch {
            sessionManager.authState.collect { state ->
                if (state != SessionManager.AuthState.FullyConnected) _state.value = null
            }
        }
    }

    /** `capabilities.preview` of the relay: the session menus offer Preview only then. */
    suspend fun relaySupported(): Boolean {
        val relay = tokenStore.getRelayServerUrl() ?: return false
        relaySupport[relay]?.let { return it }
        return relayApi.getVersion().previewCapability().also { relaySupport[relay] = it }
    }

    suspend fun agentSupport(): AgentPreviewSupport {
        val agentId = tokenStore.getAgentId() ?: return AgentPreviewSupport(offered = false, strictOptIn = false)
        if (agentId in fullSupport) return AgentPreviewSupport(offered = true, strictOptIn = true)
        val version = restApi.getAgentVersion()
        val support = AgentPreviewSupport(version.previewCapability(), version.previewsStrictCapability())
        if (support.offered && support.strictOptIn) fullSupport.add(agentId)
        return support
    }

    /** The grants of the agent and the port hints of [sessionId]. A snapshot that arrived meanwhile wins. */
    suspend fun list(sessionId: String?): PreviewsResponse {
        val before = events.get()
        val answer = restApi.getPreviews(sessionId)
        if (events.get() == before) {
            _state.value = PreviewsChangedPayload(answer.enabled, answer.reason, answer.grants)
        }
        return answer
    }

    /**
     * Makes (or reuses) the grant for [port] and asks the relay for a launch
     * link, which opens the preview at [path] (`/` when null). The link works
     * once, for 60 s: never store or log it.
     */
    suspend fun launchUrl(port: Int, sessionId: String?, path: String?): String {
        val agentId = tokenStore.getAgentId() ?: throw IllegalStateException("No agent is connected")
        val grant = restApi.createPreview(port, sessionId)
        val url = relayApi.launch(agentId, grant.id, path).url
        val scheme = url.toHttpUrlOrNull()?.scheme
        if (scheme != "https" && scheme != "http") throw IllegalStateException("Unusable preview link")
        return url
    }

    /** The agent sends `previews.changed` when the grant closes. */
    suspend fun stop(grantId: String) {
        restApi.deletePreview(grantId)
    }
}
