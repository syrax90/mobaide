package com.mobaide.app.data.securechannel

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** [SecureRequestChannels] against [AgentSocketFactory]: real handshakes and records, virtual time. */
@OptIn(ExperimentalCoroutinesApi::class)
class SecureRequestChannelsTest {

    private class Monitor : SecureChannelMonitor {
        val calls = ArrayList<String>()

        override fun handshakeSucceeded(agentId: String) {
            calls += "handshakeSucceeded"
        }

        override fun handshakeFailed(agentId: String) {
            calls += "handshakeFailed"
        }

        override fun opened(agentId: String) {
            calls += "opened"
        }

        override fun refused(agentId: String, error: String) {
            calls += "refused:$error"
        }

        override fun ticketAccepted(agentId: String, ticket: String) {
            calls += "ticketAccepted:$ticket"
        }

        override fun ticketRefused(agentId: String, ticket: String, reason: String) {
            calls += "ticketRefused:$ticket:$reason"
        }
    }

    private class Harness(scope: TestScope) {
        val relay = AgentSocketFactory(scope.backgroundScope, AGENT)
        val monitor = Monitor()
        var keyChanged = false
        val channels = SecureRequestChannels(
            sockets = relay,
            monitor = monitor,
            scope = scope.backgroundScope,
            nowMs = { scope.testScheduler.currentTime },
            keyChanged = { keyChanged },
        )

        fun params(
            agentKey: ByteArray = relay.agent.publicKey,
            pairingSecret: String? = null,
            approvalTicket: String? = null,
        ) =
            SecureConnectionParams(
                purpose = Purpose.REQUESTS,
                agentId = AGENT,
                sessionId = "",
                deviceKey = X25519KeyPair.generate(),
                agentKey = agentKey,
                hello = DeviceHello("Pixel 9"),
                deviceId = DEVICE_ID,
                pairingSecret = pairingSecret,
                approvalTicket = approvalTicket,
            )

        suspend fun get(path: String = "/api/sessions", agentKey: ByteArray = relay.agent.publicKey) =
            channels.execute(AGENT, URL, params(agentKey), SecureRequest("GET", path))
    }

    private fun SecureResponse.detail(): String? =
        (body as? JsonObject)?.get("detail")?.jsonPrimitive?.content

    @Test
    fun calls_shareOneConnection_andEachGetsTheAnswerWithItsOwnId() = runTest {
        val h = Harness(this)
        h.relay.respond = { request ->
            """{"request_id":${request["request_id"]},"status":201,"body":{"path":${request["path"]}}}"""
        }
        val body = buildJsonObject { put("kind", "claude") }

        val first = async {
            h.channels.execute(
                AGENT, URL, h.params(), SecureRequest("POST", "/api/sessions", mapOf("dry" to "1"), body),
            )
        }
        val second = async { h.get("/api/version") }

        assertEquals(JsonPrimitive("/api/sessions"), (first.await().body as JsonObject)["path"])
        assertEquals(201, second.await().status)
        val socket = h.relay.sockets.single()
        val (openRequest, one, two) = socket.received
        assertEquals(DEVICE_ID, openRequest.getValue("device_id").jsonPrimitive.content)
        assertEquals(
            Json.parseToJsonElement("""{"method":"POST","path":"/api/sessions","query":{"dry":"1"},"body":{"kind":"claude"}}"""),
            JsonObject(one - "request_id"),
        )
        val ids = listOf(one, two).map { it.getValue("request_id").jsonPrimitive.content }
        assertTrue(ids.all { Regex("[0-9a-f]{32}").matches(it) })
        assertNotEquals(ids[0], ids[1])
        assertEquals(listOf("handshakeSucceeded", "opened"), h.monitor.calls)
    }

    @Test
    fun aCallWithNoAnswer_gets504AfterThirtySeconds() = runTest {
        val h = Harness(this)
        h.relay.respond = { null }

        val response = h.get()

        assertEquals(504, response.status)
        assertEquals(30_000, testScheduler.currentTime)
    }

    @Test
    fun aDeviceThatTheAgentRemoved_gets503_andNoNewConnectionForATime() = runTest {
        val h = Harness(this)
        h.relay.openResult = """{"ok":false,"error":"device_not_enrolled"}"""

        val first = h.get()
        val second = h.get()

        assertEquals(503, first.status)
        assertEquals(SecureRequestChannels.DEVICE_REMOVED_DETAIL, first.detail())
        assertEquals(SecureRequestChannels.DEVICE_REMOVED_DETAIL, second.detail())
        assertEquals(1, h.relay.sockets.size)
        assertEquals(listOf("handshakeSucceeded", "refused:device_not_enrolled"), h.monitor.calls)

        // "Removed" lasts until the user acts: a screen that polls asks again after 30 s, not 1 s.
        advanceTimeBy(1_000)
        h.get()
        assertEquals(1, h.relay.sockets.size)

        advanceTimeBy(29_000)
        h.get()
        assertEquals(2, h.relay.sockets.size)
    }

    @Test
    fun aConnectionThatClosesUnderACall_gives503_andTheCallIsNotSentAgain() = runTest {
        val h = Harness(this)
        h.relay.respond = { null }
        val call = async { h.get() }
        runCurrent()

        h.relay.sockets.single().closeFromRelay(1006)

        assertEquals(503, call.await().status)
        assertEquals(1, h.relay.sockets.size)
        assertEquals(1, h.relay.sockets.single().received.count { "request_id" in it })
    }

    @Test
    fun aCloseWhileTheConnectionOpens_endsTheCallWith503_andTheNextCallOpensANewConnection() = runTest {
        val h = Harness(this)
        h.relay.onNewSocket = { h.channels.close() }

        val first = h.get()

        assertEquals(503, first.status)
        assertTrue(h.relay.sockets.single().cancelled)

        h.relay.onNewSocket = null
        assertEquals(200, h.get().status)
        assertEquals(2, h.relay.sockets.size)
    }

    @Test
    fun aCloseCodeOfTheRelayBeforeTheHandshake_becomesTheStatusOfTheProxyRoute() = runTest {
        for ((code, status) in listOf(4001 to 401, 4010 to 401, 4003 to 403, 4012 to 503, 4028 to 503)) {
            val h = Harness(this)
            h.relay.refuseWith = code

            assertEquals("close $code", status, h.get().status)
            assertTrue(h.monitor.calls.isEmpty())
        }
    }

    @Test
    fun anUpgradeThatTheRelayRefusesForTheToken_isUnauthorized_soTheCallerRefreshesTheToken() = runTest {
        // The relay checks the token before it accepts the WebSocket: HTTP 403, or 401.
        for ((upgradeStatus, status) in listOf(403 to 401, 401 to 401, 500 to 503, 404 to 503)) {
            val h = Harness(this)
            h.relay.failUpgradeWith = upgradeStatus

            val first = h.get()
            val second = h.get()

            assertEquals("upgrade $upgradeStatus", status, first.status)
            assertTrue(h.monitor.calls.isEmpty())
            // An unauthorized answer is not held back: the call after the refresh dials again at once.
            assertEquals("upgrade $upgradeStatus", if (status == 401) 2 else 1, h.relay.sockets.size)
            assertEquals(status, second.status)
        }
    }

    @Test
    fun anAgentThatDoesNotHoldThePinnedKey_failsTheHandshake_andNothingGoesInPlaintext() = runTest {
        val h = Harness(this)
        val pinnedKey = X25519KeyPair.generate().publicKey

        val response = h.get(agentKey = pinnedKey)

        assertEquals(503, response.status)
        assertEquals("Agent is offline", response.detail())
        assertEquals(listOf("handshakeFailed"), h.monitor.calls)
        assertTrue(h.relay.sockets.single().received.isEmpty())

        h.keyChanged = true
        advanceTimeBy(1_000)
        assertEquals(SecureRequestChannels.KEY_CHANGED_DETAIL, h.get(agentKey = pinnedKey).detail())
    }

    @Test
    fun failedHandshakesInARow_holdNewConnectionsLongerEachTime_untilAConnectionOpens() = runTest {
        val h = Harness(this)
        val pinnedKey = X25519KeyPair.generate().publicKey

        // A screen that polls every second for two minutes.
        repeat(120) {
            assertEquals(503, h.get(agentKey = pinnedKey).status)
            advanceTimeBy(1_000)
        }

        // Opened at 0, 1, 3, 7, 15, 31, 61 and 91 s: 1 s, doubled after each failure, up to 30 s.
        assertEquals(8, h.relay.sockets.size)
        assertEquals(8, h.monitor.calls.count { it == "handshakeFailed" })

        advanceTimeBy(1_000)
        assertEquals(200, h.get().status)
        advanceTimeBy(60_001)
        h.get(agentKey = pinnedKey)
        advanceTimeBy(1_000)
        h.get(agentKey = pinnedKey)
        assertEquals("an open connection starts the count again", 11, h.relay.sockets.size)
    }

    @Test
    fun anAnswerThatIsNotTheContract_closesTheConnectionWith4021() = runTest {
        val h = Harness(this)
        h.relay.respond = { """{"status":200}""" }

        val response = h.get()

        assertEquals(503, response.status)
        assertEquals(listOf(SecureCloseCodes.RECORD_INVALID), h.relay.sockets.single().closes)
    }

    @Test
    fun anAnswerThatIsNotUtf8_closesTheConnectionWith4021() = runTest {
        val h = Harness(this)
        h.relay.respond = { null }
        val response = async { h.get() }
        runCurrent()
        val socket = h.relay.sockets.single()
        val id = socket.received.last().getValue("request_id")

        socket.fromAgent("""{"request_id":$id,"status":200,"body":"""".toByteArray() + 0xff.toByte() + """"}""".toByteArray())

        assertEquals(503, response.await().status)
        assertEquals(listOf(SecureCloseCodes.RECORD_INVALID), socket.closes)
    }

    @Test
    fun aQuietConnection_closesAfterAMinute_andTheNextCallOpensANewOne() = runTest {
        val h = Harness(this)
        assertEquals(200, h.get().status)

        advanceTimeBy(60_001)
        assertEquals(listOf(1000), h.relay.sockets.single().closes)

        assertEquals(200, h.get().status)
        assertEquals(2, h.relay.sockets.size)
    }

    @Test
    fun anEnrolment_reportsTheOpenResult_closesItsConnection_andSaysNothingAboutAPin() = runTest {
        val h = Harness(this)
        val secret = "b2".repeat(32)

        assertEquals(EnrolOutcome.Enrolled, h.channels.enrol(URL, h.params(pairingSecret = secret)))
        val socket = h.relay.sockets.single()
        assertEquals(secret, socket.received.single().getValue("pairing_secret").jsonPrimitive.content)
        assertEquals(listOf(1000), socket.closes)

        h.relay.openResult = """{"ok":false,"error":"pairing_refused"}"""
        assertEquals(
            EnrolOutcome.Refused(OpenRefusal.PAIRING_REFUSED),
            h.channels.enrol(URL, h.params(pairingSecret = secret)),
        )
        assertEquals(
            EnrolOutcome.HandshakeFailed,
            h.channels.enrol(URL, h.params(agentKey = X25519KeyPair.generate().publicKey, pairingSecret = secret)),
        )
        h.relay.refuseWith = SecureCloseCodes.UNAVAILABLE
        assertEquals(
            EnrolOutcome.Unreachable(SecureCloseCodes.UNAVAILABLE),
            h.channels.enrol(URL, h.params(pairingSecret = secret)),
        )
        assertTrue(h.monitor.calls.isEmpty())
    }

    @Test
    fun anOpenWithAnApprovalTicket_bringsItInTheOpenRequest_sendsNoCall_andReportsTheOpenResultForThatTicket() = runTest {
        val h = Harness(this)

        val answer = h.channels.open(AGENT, URL, h.params(approvalTicket = TICKET))

        assertEquals(null, answer)
        assertEquals(
            Json.parseToJsonElement("""{"device_id":"$DEVICE_ID","approval_ticket":"$TICKET"}"""),
            h.relay.sockets.single().received.single(),
        )
        assertEquals(listOf("handshakeSucceeded", "opened", "ticketAccepted:$TICKET"), h.monitor.calls)

        // The open channel serves the calls that follow: the ticket went one time.
        assertEquals(200, h.get().status)
        assertEquals(1, h.relay.sockets.size)
        assertEquals(1, h.monitor.calls.count { it.startsWith("ticket") })
    }

    @Test
    fun onlyTheRefusalOfTheTicket_isReportedForTheTicket_andNoOtherEndOfItsConnectionIs() = runTest {
        val refusal = """{"ok":false,"error":"approval_refused","reason":"device_removed_later"}"""
        val results = listOf(
            refusal to "ticketRefused:$TICKET:device_removed_later",
            // A reason that is missing reads as one that this app does not know.
            """{"ok":false,"error":"approval_refused"}""" to "ticketRefused:$TICKET:ticket_invalid",
            """{"ok":false,"error":"device_not_enrolled"}""" to null,
            """{"ok":false,"error":"browsers_refused"}""" to null,
            """{"ok":false,"error":"open_refused"}""" to null,
        )
        for ((openResult, reported) in results) {
            val h = Harness(this)
            h.relay.openResult = openResult

            val answer = h.channels.open(AGENT, URL, h.params(approvalTicket = TICKET))

            assertEquals(openResult, 503, answer?.status)
            assertEquals(openResult, listOfNotNull(reported), h.monitor.calls.filter { it.startsWith("ticket") })
        }

        // The relay closed the connection: the agent did not read the ticket.
        val closed = Harness(this)
        closed.relay.refuseWith = SecureCloseCodes.UNAVAILABLE
        assertEquals(503, closed.channels.open(AGENT, URL, closed.params(approvalTicket = TICKET))?.status)
        assertTrue(closed.monitor.calls.isEmpty())

        // The same refusal for a connection that brought no ticket ends no ticket.
        val bare = Harness(this)
        bare.relay.openResult = refusal
        assertEquals(503, bare.get().status)
        assertEquals(listOf("handshakeSucceeded", "refused:approval_refused"), bare.monitor.calls)
    }

    @Test
    fun anEnrolmentWithoutAPairingSecret_isAProgrammingError() = runTest {
        val h = Harness(this)

        assertThrows(IllegalArgumentException::class.java) {
            runBlocking { h.channels.enrol(URL, h.params()) }
        }
        assertTrue(h.relay.sockets.isEmpty())
    }

    private companion object {
        const val AGENT = "agent-1"
        const val DEVICE_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
        const val URL = "wss://relay.test/relay/ws/secure/agent-1/requests?token=t"
        const val TICKET = "dGlja2V0LTE"
    }
}
