package com.mobaide.app.ui.util

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [cooldownCountdown] against a clock that also runs while the device sleeps.
 * The virtual time of the test is the time `delay` sees.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class CooldownTest {

    @Test
    fun timeAsleep_isTakenOffAtTheNextStep() = runTest {
        var asleepMs = 0L
        val shown = mutableListOf<Int>()
        val job = launch {
            cooldownCountdown(60) { currentTime + asleepMs }.collect { shown += it }
        }
        fun step() {
            advanceTimeBy(1_000)
            runCurrent()
        }

        runCurrent()
        step()
        asleepMs += 30_000
        step()
        step()
        assertEquals(listOf(59, 28, 27), shown)

        asleepMs += 60_000
        step()
        assertEquals(listOf(59, 28, 27, 0), shown)
        assertTrue("the countdown must end at 0", job.isCompleted)
    }
}
