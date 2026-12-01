package com.mobaide.app.data.securechannel

import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** The ID rules: an ID that could change the shape of a route is refused where it enters. */
class WireIdsTest {

    @Test
    fun aSessionId_isRefused_whenItCouldChangeTheShapeOfARoute() {
        for (bad in listOf(null, "", ".", "..", "a/b", "../x", "a?b", "a#b", "a\nb", "a\u0000", "\u007f", "x".repeat(256))) {
            assertFalse("refused: ${bad?.take(20)}", isValidSessionId(bad))
        }
        for (good in listOf("s1", "0f8fad5b-d9cb-469f-a165-70867728950e", "a b", "...", "a.b", "x".repeat(255), "é")) {
            assertTrue("accepted: ${good.take(20)}", isValidSessionId(good))
        }
    }

    @Test
    fun everySessionIdThatTheRuleAccepts_staysOnePathSegment() {
        for (id in listOf("s1", "a b", "...", "a.b", "%2e%2e", "a%2Fb", "é")) {
            assertTrue(id, isValidSessionId(id))
            val url = "https://relay.test/proxy/agent-1".toHttpUrl().newBuilder()
                .addPathSegment("api").addPathSegment("sessions").addPathSegment(id).addPathSegment("git")
                .build()

            assertEquals(id, listOf("proxy", "agent-1", "api", "sessions", id, "git"), url.pathSegments)
        }
    }

    @Test
    fun anAgentIdAndAUserId_matchTheIdRule() {
        for (bad in listOf(null, "", "agent/1", "agent 1", "agent.1", "a\nb", "..", "é", "x".repeat(65))) {
            assertFalse("$bad", isValidAgentId(bad))
            assertFalse("$bad", isValidUserId(bad))
        }
        for (good in listOf("A1", "agent-0123456789abcdef", "a_b-c", "x".repeat(64))) {
            assertTrue(good, isValidAgentId(good))
            assertTrue(good, isValidUserId(good))
        }
    }
}
