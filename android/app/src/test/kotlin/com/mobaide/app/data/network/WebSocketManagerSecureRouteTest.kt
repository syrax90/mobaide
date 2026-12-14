package com.mobaide.app.data.network

import com.mobaide.app.data.auth.SessionManager
import com.mobaide.app.data.auth.TokenStore
import com.mobaide.app.data.auth.UserIdentityStore
import com.mobaide.app.data.securechannel.BlockReason
import com.mobaide.app.data.securechannel.DeviceHello
import com.mobaide.app.data.securechannel.Purpose
import com.mobaide.app.data.securechannel.SecureChannelBlockedException
import com.mobaide.app.data.securechannel.SecureConnectionParams
import com.mobaide.app.data.securechannel.SecureDialer
import com.mobaide.app.data.securechannel.SecureSocketOpener
import com.mobaide.app.data.securechannel.X25519KeyPair
import io.mockk.every
import io.mockk.mockk
import io.mockk.verify
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Where [WebSocketManager.createConnection] opens an agent socket: on the
 * secure route for a pinned agent, on the plaintext route only when no account
 * on this device has a pinned key for the agent, and nowhere in every other
 * case. "Nowhere" must never become the plaintext route.
 */
class WebSocketManagerSecureRouteTest {

    private val tokenStore = mockk<TokenStore>()
    private val dialer = mockk<SecureDialer>()
    private val opener = mockk<SecureSocketOpener>()
    private val client = mockk<OkHttpClient>()
    private val plaintext = LinkedBlockingQueue<Request>()
    private val secure = LinkedBlockingQueue<Pair<Request, SecureConnectionParams>>()
    private val connections = CopyOnWriteArrayList<WebSocketConnection>()

    @Before
    fun setUp() {
        every { tokenStore.isAccessTokenExpiringSoon() } returns false
        every { tokenStore.getAccessToken() } returns "t"
        every { tokenStore.getRelayServerUrl() } returns "https://relay.test"
        every { tokenStore.getAgentId() } returns AGENT
        every { dialer.holdsApprovalTicket(any()) } returns false
        every { client.newWebSocket(any(), any()) } answers {
            plaintext += firstArg<Request>()
            mockk<WebSocket>(relaxed = true)
        }
        every { opener.open(any(), any(), any(), any()) } answers {
            secure += secondArg<Request>() to thirdArg<SecureConnectionParams>()
            mockk<WebSocket>(relaxed = true)
        }
    }

    private fun manager(sessionManager: SessionManager): WebSocketManager {
        every { sessionManager.isLoggedIn() } returns true
        return WebSocketManager(
            client = client,
            tokenStore = tokenStore,
            sessionManager = sessionManager,
            userIdentityStore = mockk<UserIdentityStore>(),
            userClient = mockk<OkHttpClient>(),
            centralServerUrl = "https://central.test",
            secureDialer = dialer,
            secureSockets = opener,
        )
    }

    private fun connect(path: String): WebSocketConnection =
        manager(mockk(relaxed = true)).createConnection(path).also {
            connections += it
            it.connect()
        }

    /** The attempt ended with no URL: it reports that it is not connected, and it opened no socket. */
    private fun assertOpensNothing(path: String) {
        val connection = connect(path)
        try {
            assertEquals(path, WsEvent.Disconnected, runBlocking { withTimeout(5_000) { connection.events.first() } })
        } finally {
            connection.disconnect()
        }
        assertTrue(path, plaintext.isEmpty())
        assertTrue(path, secure.isEmpty())
    }

    private fun params(purpose: Purpose, sessionId: String = "", agentId: String = AGENT) = SecureConnectionParams(
        purpose = purpose,
        agentId = agentId,
        sessionId = sessionId,
        deviceKey = X25519KeyPair.generate(),
        agentKey = X25519KeyPair.generate().publicKey,
        hello = DeviceHello("Pixel 9"),
        deviceId = "0f8fad5b-d9cb-469f-a165-70867728950e",
    )

    @Test
    fun aPinnedAgent_opensOnTheSecureRoute_andNeverOnThePlaintextRoute() {
        val pinned = params(Purpose.SESSION_IO, "s-1")
        every { dialer.paramsFor(AGENT, Purpose.SESSION_IO, "s-1") } returns pinned

        val connection = connect("ws/session/s-1")
        val (request, used) = try {
            checkNotNull(secure.poll(5, TimeUnit.SECONDS)) { "no secure socket was opened" }
        } finally {
            connection.disconnect()
        }

        assertEquals("/relay/ws/secure/$AGENT/session_io", request.url.encodedPath)
        assertEquals("s-1", request.url.queryParameter("session_id"))
        assertEquals("t", request.url.queryParameter("token"))
        assertSame(pinned, used)
        assertTrue(plaintext.isEmpty())
    }

    @Test
    fun anAgentThatNoAccountOnThisDevicePinned_opensOnThePlaintextRoute() {
        every { dialer.paramsFor(AGENT, Purpose.EVENTS, "") } returns null

        val connection = connect("ws/events")
        val request = try {
            checkNotNull(plaintext.poll(5, TimeUnit.SECONDS)) { "no plaintext socket was opened" }
        } finally {
            connection.disconnect()
        }

        assertEquals("https://relay.test/relay/ws/events/$AGENT?token=t", request.url.toString())
        assertNull(secure.peek())
    }

    @Test
    fun whileAnApprovalTicketWaitsForTheAgent_noAgentSocketOpens_andTheNextAttemptOpensItAfterTheAnswer() {
        val pinned = params(Purpose.EVENTS)
        every { dialer.paramsFor(AGENT, Purpose.EVENTS, "") } returns pinned
        // At the first attempt the requests connection has not brought the ticket yet.
        val attempts = AtomicInteger()
        every { dialer.holdsApprovalTicket(AGENT) } answers { attempts.incrementAndGet() == 1 }
        val attemptsAtTheOpen = AtomicInteger()
        every { opener.open(any(), any(), any(), any()) } answers {
            attemptsAtTheOpen.compareAndSet(0, attempts.get())
            secure += secondArg<Request>() to thirdArg<SecureConnectionParams>()
            mockk<WebSocket>(relaxed = true)
        }

        val connection = connect("ws/events")
        val (request, used) = try {
            checkNotNull(secure.poll(5, TimeUnit.SECONDS)) { "no secure socket was opened" }
        } finally {
            connection.disconnect()
        }

        assertEquals(2, attemptsAtTheOpen.get())
        assertEquals("/relay/ws/secure/$AGENT/events", request.url.encodedPath)
        assertSame(pinned, used)
        assertTrue(plaintext.isEmpty())
        assertNull(secure.peek())
    }

    @Test
    fun aBlockedSecureChannel_opensNoSocketAtAll() {
        for (reason in listOf(
            BlockReason.OtherAccount,
            BlockReason.KeysUnreadable,
            BlockReason.NoAccount,
            BlockReason.NoDeviceKey,
        )) {
            every { dialer.paramsFor(AGENT, Purpose.EVENTS, "") } throws SecureChannelBlockedException(reason)

            assertOpensNothing("ws/events")
        }
    }

    @Test
    fun anIdThatCouldChangeTheRoute_opensNoSocket_alsoForAnAgentWithNoPin() {
        every { dialer.paramsFor(any(), any(), any()) } returns null

        for (sessionId in listOf("a/b", "a?b=1", "a#b", "a\nb", "x".repeat(256))) {
            assertOpensNothing("ws/session/$sessionId")
        }
        for (agentId in listOf("agent/1", "agent 1", "agent%2F1", "a".repeat(65))) {
            every { tokenStore.getAgentId() } returns agentId
            assertOpensNothing("ws/events")
        }
        verify(exactly = 0) { dialer.paramsFor(any(), any(), any()) }
    }

    @Test
    fun anotherAgentsChannel_opensWithThatAgentAndItsToken_andARejectionNeverSignsTheUserOut() {
        every { dialer.paramsFor(OTHER, Purpose.EVENTS, "") } returns null
        val listener = AtomicReference<WebSocketListener>()
        every { client.newWebSocket(any(), any()) } answers {
            listener.set(secondArg())
            plaintext += firstArg<Request>()
            mockk<WebSocket>(relaxed = true)
        }
        val sessionManager = mockk<SessionManager>(relaxed = true)
        val stops = LinkedBlockingQueue<Boolean>()

        val connection = manager(sessionManager)
            .createOtherAgentEventsConnection(OTHER, token = { "other-token" }, onStopped = { stops += it })
        connection.connect()
        try {
            val request = checkNotNull(plaintext.poll(5, TimeUnit.SECONDS)) { "no socket was opened" }
            // Never the connected agent's ID or token.
            assertEquals("https://relay.test/relay/ws/events/$OTHER?token=other-token", request.url.toString())

            listener.get().onClosed(mockk(relaxed = true), 4001, "Invalid token")
            assertEquals(true, stops.poll(5, TimeUnit.SECONDS))
        } finally {
            connection.disconnect()
        }
        // That agent refused its own token: the user stays signed in.
        verify(exactly = 0) { sessionManager.invalidateUserSession(any()) }
    }

    @Test
    fun anotherAgentsChannel_waitsForThatAgentsApprovalTicket_likeTheConnectedAgent() {
        val pinned = params(Purpose.EVENTS, agentId = OTHER)
        every { dialer.paramsFor(OTHER, Purpose.EVENTS, "") } returns pinned
        val attempts = AtomicInteger()
        every { dialer.holdsApprovalTicket(OTHER) } answers { attempts.incrementAndGet() == 1 }
        val attemptsAtTheOpen = AtomicInteger()
        every { opener.open(any(), any(), any(), any()) } answers {
            attemptsAtTheOpen.compareAndSet(0, attempts.get())
            secure += secondArg<Request>() to thirdArg<SecureConnectionParams>()
            mockk<WebSocket>(relaxed = true)
        }

        val connection = manager(mockk(relaxed = true))
            .createOtherAgentEventsConnection(OTHER, token = { "other-token" }, onStopped = {})
        connection.connect()
        val (request, used) = try {
            checkNotNull(secure.poll(5, TimeUnit.SECONDS)) { "no secure socket was opened" }
        } finally {
            connection.disconnect()
        }

        assertEquals(2, attemptsAtTheOpen.get())
        assertEquals("/relay/ws/secure/$OTHER/events", request.url.encodedPath)
        assertSame(pinned, used)
        assertTrue(plaintext.isEmpty())
    }

    @Test
    fun aPathThatHasNoSecureConnection_opensNoSocket() {
        every { dialer.paramsFor(any(), any(), any()) } returns null

        assertOpensNothing("ws/other")
    }

    private companion object {
        const val AGENT = "agent-1"
        const val OTHER = "agent-2"
    }
}
