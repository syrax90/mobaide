package com.mobaide.app.notifications

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [RecentAttentions] stops a second delivery of one attention from ringing
 * twice, but must never mute a later, real alert. The clock is a plain
 * variable, so no test sleeps.
 */
class RecentAttentionsTest {

    private var now = 0L
    private val recent = RecentAttentions(windowMs = WINDOW_MS, now = { now })

    private fun key(
        agentId: String? = "agent-a",
        sessionId: String = "s1",
        reason: String? = "awaiting_permission",
        requestId: String? = "r:1:aaaaaa",
    ) = RecentAttentions.Key(agentId, sessionId, reason, requestId)

    @Test
    fun aSecondDelivery_ringsOnce_untilTheWindowEnds() {
        assertTrue(recent.firstSighting(key()))

        now = WINDOW_MS - 1
        assertFalse(recent.firstSighting(key()))

        // A lost clear must not mute the session for good: its next attention
        // of the same reason rings once the window has passed.
        now = WINDOW_MS
        assertTrue(recent.firstSighting(key()))
    }

    @Test
    fun anotherComputerReasonOrRequest_isANewAttention() {
        assertTrue(recent.firstSighting(key()))

        // Session IDs are unique only on one computer.
        assertTrue(recent.firstSighting(key(agentId = "agent-b")))
        assertTrue(recent.firstSighting(key(reason = "turn_finished")))
        assertTrue(recent.firstSighting(key(requestId = "r:2:bbbbbb")))
    }

    @Test
    fun forget_letsTheSessionRingAgain_onThatComputerOnly() {
        // A cleared attention of the connected computer: its next one is new.
        recent.firstSighting(key(agentId = "agent-a"))
        recent.firstSighting(key(agentId = "agent-b"))

        recent.forget("agent-a", "s1")

        assertTrue(recent.firstSighting(key(agentId = "agent-a")))
        assertFalse(recent.firstSighting(key(agentId = "agent-b")))
    }

    private companion object {
        const val WINDOW_MS = 5_000L
    }
}
