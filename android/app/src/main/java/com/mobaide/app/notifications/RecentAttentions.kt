package com.mobaide.app.notifications

import android.os.SystemClock

/**
 * The attentions alerted in the last [windowMs], so a second delivery of one
 * attention does not ring again: two relay tunnels of one agent for a moment,
 * or an agent switch while both sockets carry the same computer.
 *
 * Only a short window, never a lasting memory: no event says that another
 * computer's attention cleared, so a lasting key would mute that session's
 * next alert of the same reason. A cleared attention of the connected
 * computer [forget]s its session at once.
 */
class RecentAttentions(
    private val windowMs: Long = WINDOW_MS,
    private val now: () -> Long = SystemClock::elapsedRealtime,
) {
    data class Key(
        val agentId: String?,
        val sessionId: String,
        val reason: String?,
        val requestId: String?,
    )

    // Insertion order is time order: a key is never put again while present.
    private val alertedAt = LinkedHashMap<Key, Long>()

    /** True, and remembered, when [key] was not alerted within the window. */
    @Synchronized
    fun firstSighting(key: Key): Boolean {
        val time = now()
        alertedAt.values.removeAll { time - it >= windowMs }
        if (key in alertedAt) return false
        if (alertedAt.size >= MAX_KEYS) alertedAt.remove(alertedAt.keys.first())
        alertedAt[key] = time
        return true
    }

    @Synchronized
    fun forget(agentId: String?, sessionId: String) {
        alertedAt.keys.removeAll { it.agentId == agentId && it.sessionId == sessionId }
    }

    private companion object {
        const val WINDOW_MS = 5_000L
        const val MAX_KEYS = 128
    }
}
