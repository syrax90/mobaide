package com.mobaide.app.data.chat

import com.mobaide.app.data.auth.SessionManager
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * [ChatSessionCache] keeps the card states of a session only while it keeps
 * that session's timeline: an evicted, removed or cleared session forgets them.
 */
class ChatSessionCacheTest {

    private val cache = ChatSessionCache(
        mockk<SessionManager> { every { authState } returns MutableStateFlow(SessionManager.AuthState.FullyConnected) },
    )

    private val sent = mapOf("toolu_1" to ChatCardViewState(sent = true))

    private val none = emptyMap<String, ChatCardViewState>()

    private fun timeline() = ChatTimeline("e1", 1, JsonObject(emptyMap()), ChatState(), emptyList(), truncated = false)

    @Test
    fun cardStates_liveOnlyAsLongAsTheTimelineOfTheirSession() {
        cache.putCards("s0", sent)
        assertEquals("no timeline, no card states", none, cache.cards("s0"))

        for (i in 0..5) cache.put("s$i", timeline())
        for (i in 0..2) cache.putCards("s$i", sent)
        cache.get("s0")
        cache.put("s6", timeline())

        assertEquals("a session opened again is kept", sent, cache.cards("s0"))
        assertEquals("the least recently used session is evicted with its cards", none, cache.cards("s1"))

        cache.putCards("s2", none)
        cache.put("s2", timeline())
        assertEquals("an empty map removes the entry", none, cache.cards("s2"))

        cache.putCards("s2", sent)
        cache.remove("s2")
        cache.put("s2", timeline())
        assertEquals(none, cache.cards("s2"))
    }
}
