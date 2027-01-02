package com.mobaide.app.data.network

import com.mobaide.app.data.auth.SessionManager
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import okhttp3.OkHttpClient
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.encodeUtf8
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * A burst that arrives while the collector (the main thread in the app) is busy.
 * A `session_io` stream has no sequence numbers, so nothing repairs a lost frame.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class WebSocketConnectionBurstTest {

    @Test
    fun aFullRelayQueue_reachesACollectorThatIsBehind_wholeAndInOrder() = runTest {
        val opened = CompletableDeferred<WebSocketListener>()
        val client = mockk<OkHttpClient> {
            every { newWebSocket(any(), any()) } answers {
                opened.complete(secondArg())
                mockk<WebSocket>(relaxed = true)
            }
        }
        val conn = WebSocketConnection(
            client = client,
            sessionManager = mockk<SessionManager>(relaxed = true),
            urlProvider = { "wss://example.com/ws/session/abc?token=ok" },
            isAuthenticated = { true },
        )
        val received = mutableListOf<String>()
        backgroundScope.launch(start = CoroutineStart.UNDISPATCHED) {
            conn.events.collect { received += (it as WsEvent.Binary).bytes.utf8() }
        }
        conn.connect()
        val listener = opened.await()
        val socket = mockk<WebSocket>(relaxed = true)

        // The relay queues up to 5,000 frames for a stalled client and sends them at once.
        val burst = List(5_000) { "frame $it" }
        burst.forEach { listener.onMessage(socket, it.encodeUtf8()) }
        assertEquals("pre-condition: the collector has not run yet", 0, received.size)
        runCurrent()

        assertEquals(burst, received)
        conn.disconnect()
    }
}
