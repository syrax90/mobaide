package com.mobaide.app.ui.util

import android.os.SystemClock
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlin.math.ceil

/**
 * Counts [seconds] down to 0 and emits the seconds left after each step.
 *
 * `delay` stands still while the device sleeps or the system freezes the app,
 * and that is where the user reads the mail with the code. So a clock that also
 * runs in that time gives the seconds left; a step takes off at least one.
 */
internal fun cooldownCountdown(
    seconds: Int,
    nowMs: () -> Long = SystemClock::elapsedRealtime,
): Flow<Int> = flow {
    val deadline = nowMs() + seconds * 1000L
    var remaining = seconds
    while (remaining > 0) {
        delay(1000)
        val left = ceil((deadline - nowMs()) / 1000.0).toInt()
        remaining = minOf(remaining - 1, left).coerceAtLeast(0)
        emit(remaining)
    }
}
