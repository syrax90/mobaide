package com.mobaide.app.ui.chat

import com.mobaide.app.data.chat.ChatBackgroundWork
import com.mobaide.app.data.chat.ChatRetry
import com.mobaide.app.data.chat.ChatState
import com.mobaide.app.data.chat.ChatStatus
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * [chatStatusLine] while the running turn waits to retry a failed model call:
 * the wait replaces "Working" and "Background task", and is read out in full.
 */
class ChatStatusLineRetryTest {

    private val now = 1_762_534_800_000L

    private fun running(retry: ChatRetry?) = ChatState(
        status = ChatStatus.RUNNING,
        turnStartedAt = "2026-11-07T16:59:00+00:00",
        background = ChatBackgroundWork.WAITING,
        retry = retry,
    )

    private fun line(retry: ChatRetry?) = chatStatusLine(live = true, state = running(retry), nowMs = now) { "14:05" }

    @Test
    fun aRetryWait_replacesTheRunningTurnsLine_andIsSpokenInFull() {
        val waiting = line(ChatRetry(2, "2026-11-07T17:05:00+00:00", ChatRetry.RATE_LIMIT, "Too many"))

        assertEquals("Retry 2 at 14:05 · Rate limit", waiting.text)
        assertEquals(waiting.text, waiting.spoken)
        assertEquals("Background task", line(null).text.substringBefore(" · "))
    }

    @Test
    fun anUnknownReason_readsAsAModelError_neverItsMessage_withNoTimeItLacks() {
        assertEquals("Retry 3 · Model error", line(ChatRetry(3, null, "quota", "Gateway timeout")).text)
        assertEquals("Retry 3 · Model error", line(ChatRetry(3, "not a time", "quota", null)).text)
    }
}
