package com.mobaide.app.data.securechannel

import android.os.SystemClock

private val ID_PATTERN = Regex("[A-Za-z0-9_-]{1,64}")
private const val MAX_SESSION_ID_BYTES = 255

/**
 * An agent ID goes into relay routes, into the handshake prologue and into
 * the names of pinned keys. Any other form is refused where the ID enters:
 * no pin, no connection, no call.
 */
fun isValidAgentId(agentId: String?): Boolean = agentId != null && ID_PATTERN.matches(agentId)

/** The pinned keys are stored for each user ID, so the same rule holds for it. */
fun isValidUserId(userId: String?): Boolean = userId != null && ID_PATTERN.matches(userId)

/**
 * A session ID that goes into a path or a query must not be able to change
 * the shape of the route, also when it comes from a notification or a link.
 */
fun isValidSessionId(sessionId: String?): Boolean =
    !sessionId.isNullOrEmpty() &&
        // A URL builder drops "." and lets ".." remove the segment before it.
        sessionId != "." && sessionId != ".." &&
        sessionId.toByteArray(Charsets.UTF_8).size <= MAX_SESSION_ID_BYTES &&
        sessionId.none { it == '/' || it == '?' || it == '#' || it.isISOControl() }

/**
 * Milliseconds on a clock that keeps running while the device sleeps. The
 * liveness limit of a secure connection must count that time: a clock that
 * stops in deep sleep would let a record stay unconfirmed for hours. A JVM
 * with no device clock (a unit test) gets the monotonic clock instead.
 */
fun sleepCountingClockMs(): Long =
    SystemClock.elapsedRealtime().takeIf { it != 0L } ?: (System.nanoTime() / 1_000_000)
