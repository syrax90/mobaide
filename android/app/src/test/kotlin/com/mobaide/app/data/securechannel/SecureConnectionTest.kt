package com.mobaide.app.data.securechannel

import com.mobaide.app.testing.ProtocolFixtures
import io.mockk.mockk
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okhttp3.Request
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.decodeHex
import okio.ByteString.Companion.toByteString
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [SecureConnection] against [TestAgent]: the real handshake and the real
 * record ciphers, with the socket and the clock in the hands of the test.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SecureConnectionTest {

    private class FakeTransport : SecureTransport {
        val sent = ArrayList<ByteArray>()
        val closes = ArrayList<Pair<Int, String>>()
        var accepts = true

        override fun send(frame: ByteString): Boolean {
            if (accepts) sent += frame.toByteArray()
            return accepts
        }

        override fun queueSize(): Long = 0

        override fun close(code: Int, reason: String) {
            closes += code to reason
        }
    }

    private class Events : SecureConnectionEvents {
        var handshakes = 0
        var opens = 0
        val messages = ArrayList<ByteArray>()
        val ends = ArrayList<SecureEnd>()

        override fun onHandshake() {
            handshakes++
        }

        override fun onOpen() {
            opens++
        }

        override fun onMessage(message: ByteArray) {
            messages += message
        }

        override fun onEnd(end: SecureEnd) {
            ends += end
        }
    }

    private class Harness(
        scope: TestScope,
        pairingSecret: String? = null,
        private val purpose: Purpose = Purpose.REQUESTS,
        pinnedKey: ByteArray? = null,
    ) {
        val agent = TestAgent()
        val transport = FakeTransport()
        val events = Events()
        val sessionId = if (purpose == Purpose.SESSION_IO) "session-1" else ""

        /** Time that the device slept: the clock counts it, and no timer ran in it. */
        var sleptMs = 0L
        val connection = SecureConnection(
            SecureConnectionParams(
                purpose = purpose,
                agentId = AGENT,
                sessionId = sessionId,
                deviceKey = X25519KeyPair.generate(),
                agentKey = pinnedKey ?: agent.publicKey,
                hello = DeviceHello("Pixel 9"),
                deviceId = DEVICE_ID,
                pairingSecret = pairingSecret,
            ),
            transport,
            events,
            scope.backgroundScope,
            nowMs = { scope.testScheduler.currentTime + sleptMs },
        )
        private val scheduler = scope.testScheduler

        /** Up to the open request on the wire. Returns that request as the agent reads it. */
        fun handshake(): String? {
            connection.start()
            val message2 = agent.answer(transport.sent[0], buildPrologue(purpose, AGENT, sessionId))
            connection.onFrame(message2.toByteString())
            scheduler.runCurrent()
            return agent.open(transport.sent[1])
        }

        fun fromAgent(message: String) = fromAgent(message.toByteArray())

        fun fromAgent(message: ByteArray) {
            agent.channel.seal(message).forEach { connection.onFrame(it.toByteString()) }
        }

        fun open() {
            handshake()
            fromAgent("""{"ok":true}""")
            scheduler.runCurrent()
        }
    }

    @Test
    fun theConnectionOpensOnlyAfterTheOpenResult_andThenCarriesMessagesBothWays() = runTest {
        val h = Harness(this)

        val openRequest = h.handshake()
        assertEquals(mapOf("device_id" to DEVICE_ID), Json.decodeFromString<Map<String, String>>(openRequest!!))
        assertEquals(1, h.events.handshakes)
        assertEquals(0, h.events.opens)
        assertFalse(h.connection.send("early".toByteArray()))

        h.fromAgent("""{"ok":true}""")
        assertEquals(1, h.events.opens)
        val large = ByteArray(200_000) { (it % 251).toByte() }
        assertTrue(h.connection.send(large))
        runCurrent()
        h.fromAgent("from the agent")

        val received = h.transport.sent.drop(2).mapNotNull { h.agent.channel.open(it) }.single()
        assertArrayEquals(large, received)
        assertEquals(listOf("from the agent"), h.events.messages.map { it.toString(Charsets.UTF_8) })
        assertTrue(h.events.ends.isEmpty())
        assertTrue(h.transport.closes.isEmpty())
    }

    @Test
    fun thePairingSecret_goesInsideTheChannel_inTheOpenRequestOnly() = runTest {
        val secret = "b2".repeat(32)
        val h = Harness(this, pairingSecret = secret)

        val openRequest = h.handshake()

        assertEquals(
            mapOf("device_id" to DEVICE_ID, "pairing_secret" to secret),
            Json.decodeFromString<Map<String, String>>(openRequest!!),
        )
        assertFalse(h.transport.sent.any { it.toString(Charsets.ISO_8859_1).contains(secret) })
        assertFalse(h.connection.toString().contains(secret))
    }

    @Test
    fun aRefusalInTheOpenResult_endsTheConnectionWithThatFact() = runTest {
        for (error in listOf(OpenRefusal.DEVICE_NOT_ENROLLED, OpenRefusal.PAIRING_REFUSED, OpenRefusal.OPEN_REFUSED)) {
            val h = Harness(this)
            h.handshake()

            h.fromAgent("""{"ok":false,"error":"$error"}""")

            assertEquals(listOf<SecureEnd>(SecureEnd.Refused(error)), h.events.ends)
            assertEquals(0, h.events.opens)
            assertEquals(listOf(1000), h.transport.closes.map { it.first })
        }
    }

    @Test
    fun anOpenResultThatIsNotTheContract_closesWith4021() = runTest {
        val notUtf8 = """{"ok":true,"note":"""".toByteArray() + 0xff.toByte() + """"}""".toByteArray()
        val notTheContract = listOf("not json", "[true]", """{"ok":"true"}""", """{"error":"x"}""").map { it.toByteArray() }
        for (result in notTheContract + notUtf8) {
            val h = Harness(this)
            h.handshake()

            h.fromAgent(result)

            assertEquals(result.toString(Charsets.UTF_8), listOf<SecureEnd>(SecureEnd.RecordInvalid), h.events.ends)
            assertEquals(0, h.events.opens)
            assertEquals(listOf(SecureCloseCodes.RECORD_INVALID), h.transport.closes.map { it.first })
        }
    }

    @Test
    fun anAnswerThatDoesNotProveTheAgentKey_failsTheHandshake() = runTest {
        val h = Harness(this)
        h.connection.start()
        val message2 = TestAgent().let { other ->
            // Another agent cannot read message 1, so it answers a handshake of its own.
            val device = DeviceHandshake(X25519KeyPair.generate(), other.publicKey, ByteArray(0))
            other.answer(device.start(DeviceHello("Pixel 9")), ByteArray(0))
        }

        h.connection.onFrame(message2.toByteString())

        assertEquals(listOf<SecureEnd>(SecureEnd.HandshakeFailed), h.events.ends)
        assertEquals(0, h.events.handshakes)
        assertEquals(listOf(SecureCloseCodes.HANDSHAKE_FAILED), h.transport.closes.map { it.first })
        assertEquals(1, h.transport.sent.size)
    }

    @Test
    fun aPinnedKeyThatTheHandshakeCannotUse_failsTheHandshake() = runTest {
        // The key agreement with this key gives the all-zero secret.
        val h = Harness(this, pinnedKey = ByteArray(32))

        h.connection.start()

        assertEquals(listOf<SecureEnd>(SecureEnd.HandshakeFailed), h.events.ends)
        assertEquals(listOf(SecureCloseCodes.HANDSHAKE_FAILED), h.transport.closes.map { it.first })
        assertTrue(h.transport.sent.isEmpty())
    }

    @Test
    fun noSecondHandshakeMessageInTime_closesWith4020() = runTest {
        val h = Harness(this)
        h.connection.start()

        advanceTimeBy(9_999)
        assertTrue(h.events.ends.isEmpty())
        advanceTimeBy(2)

        assertEquals(listOf<SecureEnd>(SecureEnd.HandshakeFailed), h.events.ends)
    }

    @Test
    fun noOpenResultInTime_closesWith4027() = runTest {
        val h = Harness(this)
        h.handshake()

        advanceTimeBy(10_001)

        assertEquals(listOf<SecureEnd>(SecureEnd.Timeout), h.events.ends)
        assertEquals(listOf(SecureCloseCodes.TIMEOUT), h.transport.closes.map { it.first })
        assertEquals(0, h.events.opens)
    }

    @Test
    fun aRecordThatDoesNotDecrypt_closesWith4021_andGivesNothingMore() = runTest {
        val h = Harness(this)
        h.open()
        val record = h.agent.seal("changed on the way").single()
        record[record.lastIndex] = (record.last().toInt() xor 1).toByte()

        h.connection.onFrame(record.toByteString())
        h.connection.onFrame(ByteArray(40).toByteString())

        assertEquals(listOf<SecureEnd>(SecureEnd.RecordInvalid), h.events.ends)
        assertTrue(h.events.messages.isEmpty())
        assertFalse(h.connection.send("after".toByteArray()))
    }

    @Test
    fun recordsThatStayUnconfirmed_closeWith4027() = runTest {
        val h = Harness(this)
        h.open()

        advanceTimeBy(90_000)
        assertTrue(h.events.ends.isEmpty())
        advanceTimeBy(1_001)

        assertEquals(listOf<SecureEnd>(SecureEnd.Timeout), h.events.ends)
    }

    @Test
    fun recordsHeldOverASleepPastTheLimit_haveNoEffect_evenAfterALatePing() = runTest {
        val h = Harness(this)
        h.open()

        h.sleptMs = 91_000
        h.connection.onFrame(h.agent.channel.ping().toByteString())
        h.fromAgent("held back by the relay")

        assertEquals(listOf<SecureEnd>(SecureEnd.Timeout), h.events.ends)
        assertTrue(h.events.messages.isEmpty())
    }

    @Test
    fun aConnectionWhoseRecordsTheAgentConfirms_pingsEvery30Seconds_andStaysOpen() = runTest {
        val h = Harness(this)
        h.open()
        var read = h.transport.sent.size

        repeat(6) {
            advanceTimeBy(30_000)
            runCurrent()
            val fresh = h.transport.sent.drop(read)
            read = h.transport.sent.size
            assertEquals(1, fresh.size)
            assertNull(h.agent.channel.open(fresh.single()))
            h.connection.onFrame(h.agent.channel.ping().toByteString())
        }

        assertTrue(h.events.ends.isEmpty())
        assertTrue(h.connection.send("still open".toByteArray()))
    }

    @Test
    fun aSleepingDevice_thatOnlyTheRecordsOfTheAgentWake_stillConfirmsThemEvery30Seconds() = runTest {
        val h = Harness(this)
        h.open()
        var read = h.transport.sent.size

        repeat(6) {
            // The record wakes the device for a moment: too short for a timer to end.
            h.sleptMs += 30_000
            h.connection.onFrame(h.agent.channel.ping().toByteString())
            runCurrent()

            h.transport.sent.drop(read).forEach { assertNull(h.agent.channel.open(it)) }
            read = h.transport.sent.size
            assertEquals(h.agent.channel.recordsSent, h.agent.channel.recordsAcked)
        }

        assertTrue(h.events.ends.isEmpty())
    }

    @Test
    fun aSocketThatClosedByItself_andACloseByTheOwner_reportNothing() = runTest {
        val gone = Harness(this)
        gone.open()
        gone.connection.transportGone()
        advanceTimeBy(200_000)
        assertTrue(gone.events.ends.isEmpty())
        assertTrue(gone.transport.closes.isEmpty())
        assertFalse(gone.connection.send("late".toByteArray()))

        val closed = Harness(this)
        closed.open()
        closed.connection.close()
        advanceTimeBy(200_000)
        assertTrue(closed.events.ends.isEmpty())
        assertEquals(listOf(1000), closed.transport.closes.map { it.first })
    }

    @Test
    fun aSocketThatTakesNoFrame_endsTheConnection() = runTest {
        val h = Harness(this)
        h.transport.accepts = false

        h.connection.start()

        assertEquals(listOf<SecureEnd>(SecureEnd.SendFailed), h.events.ends)
    }

    @Test
    fun aMessageOfAJsonStreamThatIsNotUtf8OrNotJson_closesWith4021_andReachesNobody() = runTest {
        val notUtf8 = """{"type":"""".toByteArray() + 0xff.toByte() + """"}""".toByteArray()
        for (message in listOf(notUtf8, "not json".toByteArray(), "word".toByteArray(), """{"type":""".toByteArray())) {
            val relay = AgentSocketFactory(backgroundScope, AGENT, purpose = Purpose.EVENTS)
            val texts = ArrayList<String>()
            val closes = ArrayList<Int>()
            SecureSocketOpener(mockk(relaxed = true), backgroundScope, nowMs = { testScheduler.currentTime }).open(
                relay,
                Request.Builder().url("https://relay.test/relay/ws/secure/$AGENT/events").build(),
                SecureConnectionParams(
                    purpose = Purpose.EVENTS,
                    agentId = AGENT,
                    sessionId = "",
                    deviceKey = X25519KeyPair.generate(),
                    agentKey = relay.agent.publicKey,
                    hello = DeviceHello("Pixel 9"),
                    deviceId = DEVICE_ID,
                ),
                object : WebSocketListener() {
                    override fun onMessage(webSocket: WebSocket, text: String) {
                        texts += text
                    }

                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                        closes += code
                    }
                },
            )
            runCurrent()
            val socket = relay.sockets.single()
            socket.fromAgent("""{"type":"sessions.changed"}""")

            socket.fromAgent(message)

            val case = message.toString(Charsets.UTF_8)
            assertEquals(case, listOf("""{"type":"sessions.changed"}"""), texts)
            assertEquals(case, listOf(SecureCloseCodes.RECORD_INVALID), closes)
            assertEquals(case, listOf(SecureCloseCodes.RECORD_INVALID), socket.closes)
        }
    }
}

/** [TestAgent] is a faithful agent: it gives the second handshake message of the shared vectors. */
class TestAgentTest {

    @Serializable
    private data class HandshakeFile(val keys: Map<String, String>, val handshakes: List<HandshakeCase>)

    @Serializable
    private data class HandshakeCase(
        val name: String,
        val purpose: Int,
        val agent_id: String,
        val session_id: String,
        val message_1_hex: String,
        val message_2_hex: String,
        val handshake_hash_hex: String,
    )

    private val file: HandshakeFile = ProtocolFixtures.load("secure_channel/handshake.json")

    private fun key(name: String): X25519KeyPair =
        X25519KeyPair.fromPrivateKey(file.keys.getValue("${name}_private_hex").decodeHex().toByteArray())

    @Test
    fun theAnswer_isTheSecondMessageOfEachSharedVector() {
        assertTrue(file.handshakes.isNotEmpty())
        for (case in file.handshakes) {
            val agent = TestAgent(key("agent_static"))
            val prologue = buildPrologue(
                Purpose.entries.first { it.value == case.purpose }, case.agent_id, case.session_id,
            )

            val message2 = agent.answer(case.message_1_hex.decodeHex().toByteArray(), prologue, key("agent_ephemeral"))

            assertEquals(case.name, case.message_2_hex, message2.toByteString().hex())
            assertEquals(case.name, case.handshake_hash_hex, agent.channel.handshakeHash.toByteString().hex())
            assertArrayEquals(case.name, key("device_static").publicKey, agent.deviceKey)
        }
    }

    @Test
    fun aMessageForAnotherAgent_isRefused() {
        val case = file.handshakes.first()

        assertThrows(NoiseException::class.java) {
            TestAgent().answer(case.message_1_hex.decodeHex().toByteArray(), ByteArray(0))
        }
    }
}

private const val AGENT = "agent-1"
private const val DEVICE_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
