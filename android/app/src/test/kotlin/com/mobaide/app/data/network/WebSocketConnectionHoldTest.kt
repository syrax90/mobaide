package com.mobaide.app.data.network

import com.mobaide.app.data.auth.SessionManager
import io.mockk.every
import io.mockk.mockk
import io.mockk.slot
import java.io.IOException
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.OkHttpClient
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * A hold of [WebSocketConnection] (an approval ticket that waits for the
 * agent) opened nothing: the next attempt comes when the hold ends, and the
 * backoff of real failures stays as it was. An attempt with no URL is not
 * repeated: only a forced reconnect asks again.
 */
class WebSocketConnectionHoldTest {

    private fun clientCapturingListeners(): Pair<OkHttpClient, Channel<WebSocketListener>> {
        val client = mockk<OkHttpClient>()
        val listeners = Channel<WebSocketListener>(capacity = Channel.UNLIMITED)
        val listener = slot<WebSocketListener>()
        every { client.newWebSocket(any(), capture(listener)) } answers {
            listeners.trySend(listener.captured)
            mockk<WebSocket>(relaxed = true)
        }
        return client to listeners
    }

    private fun nextListener(listeners: Channel<WebSocketListener>, withinMs: Long): WebSocketListener? =
        runBlocking { withTimeoutOrNull(withinMs) { listeners.receive() } }

    @Test
    fun heldAttempts_openTheSocketWhenTheHoldEnds_andLeaveTheBackoffOfAFailureAtItsFirstStep() {
        val (client, listeners) = clientCapturingListeners()
        // Three holds, then the agent answered the ticket.
        val holds = ArrayDeque(listOf(HOLD_MS, HOLD_MS, HOLD_MS))
        val connection = WebSocketConnection(
            client = client,
            sessionManager = mockk<SessionManager>(relaxed = true),
            urlProvider = { "wss://relay.test/relay/ws/secure/agent-1/events?token=t" },
            isAuthenticated = { true },
            holdMs = { synchronized(holds) { holds.removeFirstOrNull() ?: 0L } },
        )
        try {
            connection.connect()
            // With the backoff added to each hold, the socket came after 1 + 2 + 4 seconds.
            val first = nextListener(listeners, withinMs = 2_000)
            assertNotNull("the socket did not open when the holds ended", first)

            first!!.onFailure(mockk(relaxed = true), IOException("refused"), null)

            // The first backoff step is 1 second; holds that had doubled it would wait 8.
            val retry = nextListener(listeners, withinMs = 2_500)
            assertNotNull("the retry after the failure did not come at the first backoff step", retry)
        } finally {
            connection.disconnect()
        }
    }

    @Test
    fun anAttemptWithNoUrl_isNotRepeated_andTheForcedReconnectOpensTheSocket() {
        val (client, listeners) = clientCapturingListeners()
        // The URL of a computer that this device cannot use yet: none, then its secure route.
        var url: String? = null
        val attempts = Channel<Unit>(capacity = Channel.UNLIMITED)
        val connection = WebSocketConnection(
            client = client,
            sessionManager = mockk<SessionManager>(relaxed = true),
            urlProvider = { attempts.trySend(Unit); url },
            isAuthenticated = { true },
        )
        try {
            connection.connect()
            assertNotNull(runBlocking { withTimeoutOrNull(2_000) { attempts.receive() } })
            // A failed attempt would come again after the first backoff step of 1 second.
            assertNull("the connection asked again by itself", runBlocking { withTimeoutOrNull(1_500) { attempts.receive() } })

            url = "wss://relay.test/relay/ws/secure/agent-1/events?token=t"
            connection.forceReconnect()

            assertNotNull("the socket did not open", nextListener(listeners, withinMs = 2_000))
        } finally {
            connection.disconnect()
        }
    }

    private companion object {
        const val HOLD_MS = 50L
    }
}
