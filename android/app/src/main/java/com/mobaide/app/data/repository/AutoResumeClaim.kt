package com.mobaide.app.data.repository

import javax.inject.Inject
import javax.inject.Singleton

/**
 * Spends the one auto-resume of an agent's sessions list ahead of time. A
 * switch that opens a session or the create wizard on top of the new agent's
 * list claims it: Back to that list must stay there, not bounce the user into
 * the last-used session. App-scoped, because the list's ViewModel is made only
 * when the list first shows, after the switch.
 */
@Singleton
class AutoResumeClaim @Inject constructor() {
    @Volatile
    private var claimedAgentId: String? = null

    fun claim(agentId: String) {
        claimedAgentId = agentId
    }

    fun clear() {
        claimedAgentId = null
    }

    /** True once for the claimed [agentId], which then has no claim left. */
    @Synchronized
    fun take(agentId: String?): Boolean {
        if (agentId == null || agentId != claimedAgentId) return false
        claimedAgentId = null
        return true
    }
}
