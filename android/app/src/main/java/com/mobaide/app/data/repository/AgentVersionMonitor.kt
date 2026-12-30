package com.mobaide.app.data.repository

import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.network.RestApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Observes the running agent's version vs. the rolled-out manifest.
 *
 * A single ``GET /api/version`` against the authenticated agent yields
 * both fields: ``server_version`` is the agent that is running right now;
 * ``latest_agent_version`` is the manifest pointer that ``central_server``
 * forwarded to the agent at ``auth_ok`` (or via a mid-connection
 * ``agent_manifest_update`` control frame). When they differ, the UI
 * surfaces a non-blocking banner — the staged-binary auto-updater is
 * already applying the update silently once the agent is idle, so the
 * banner exists to make the wait visible (and to expose the
 * "Install now" CTA that calls ``force_update_now`` on the agent).
 *
 * Lives alongside [VersionGateRepository] in the repository layer and
 * surfaces a domain-state ``StateFlow``; not a raw network client.
 *
 * The probe goes through the agent-scoped [RestApi] (not [com.mobaide.app.data.network.CentralApi])
 * so the request carries the mobile-access bearer token via
 * [com.mobaide.app.data.auth.AuthInterceptor]. In relay mode the URL
 * resolves to ``{central}/proxy/{agent_id}/api/version`` which requires
 * that header; routing through [com.mobaide.app.data.network.CentralApi]
 * would 401, and [com.mobaide.app.data.auth.CentralAuthInterceptor]
 * treats any 401 as a terminal session-rejection and logs the user out.
 *
 * DI is wired exclusively through [com.mobaide.app.di.RepositoryModule]
 * (matching every other class in this package) — no class-level Hilt
 * annotations are needed.
 */
class AgentVersionMonitor(
    private val restApi: RestApi,
    private val tokenStore: TokenStore,
) {
    data class Outdated(val currentVersion: String, val latestVersion: String)

    private val _outdated = MutableStateFlow<Outdated?>(null)
    val outdated: StateFlow<Outdated?> = _outdated.asStateFlow()

    /** The computer that [outdated] describes. The monitor is a singleton that outlives a switch. */
    private var probedAgentId: String? = null

    /**
     * Re-evaluate the agent version state.
     *
     * Best-effort: a failed probe keeps the previous state so a flap does not blink the banner
     * away, but a switch to another computer clears it first. Returns ``true`` only when a fresh
     * response for the still-current computer was applied.
     */
    suspend fun probe(): Boolean {
        val agentId = tokenStore.getAgentId()
        if (agentId != probedAgentId) {
            probedAgentId = agentId
            _outdated.value = null
        }
        if (tokenStore.getEffectiveBaseUrl() == null) return false
        val info = try {
            restApi.getAgentVersion()
        } catch (_: Throwable) {
            return false
        }
        if (tokenStore.getAgentId() != agentId) return false
        val latest = info.latest_agent_version
        _outdated.value =
            if (!latest.isNullOrBlank() && latest != info.server_version) {
                Outdated(currentVersion = info.server_version, latestVersion = latest)
            } else {
                null
            }
        return true
    }

    fun reset() {
        _outdated.value = null
    }
}
