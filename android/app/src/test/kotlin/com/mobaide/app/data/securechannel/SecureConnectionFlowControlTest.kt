package com.mobaide.app.data.securechannel

import kotlin.time.Duration.Companion.seconds
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Flow control of [SecureConnection] ("Secure channel flow control" in
 * PROTOCOL.md) over a slow link, in virtual time. The agent side is
 * [TestAgent] with the two rules of the contract written out here, so each
 * direction is checked against the rule and not against the device's own code.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SecureConnectionFlowControlTest {

    private class Sent(val size: Int, val at: Long)

    /** One connection over a link that delivers [LINK_BYTES_PER_SECOND] in each direction. */
    private class Harness(private val scope: TestScope, private val agentConfirms: Boolean = true) {
        val agent = TestAgent()
        val ends = ArrayList<SecureEnd>()
        val deviceReceived = ArrayList<ByteArray>()
        val agentReceived = ArrayList<ByteArray>()

        /** The bytes that the device put on the wire after the open request. */
        var deviceBytesOnWire = 0L

        /** The most bytes of the device that waited on the link at one time. */
        var maxBacklog = 0L
        private var backlog = 0L

        private val handshakeFrames = ArrayList<ByteArray>()
        private var linkOpen = false
        private val toAgent = Channel<ByteArray>(Channel.UNLIMITED)
        private val toDevice = Channel<ByteArray>(Channel.UNLIMITED)
        private var agentReceivedSincePing = 0L

        // Each record of the agent, in the order of its counters.
        private val agentSent = ArrayList<Sent>()
        var maxAgentUnconfirmedBytes = 0L
        var maxAgentUnconfirmedMs = 0L

        private val transport = object : SecureTransport {
            override fun send(frame: ByteString): Boolean {
                val bytes = frame.toByteArray()
                if (!linkOpen) {
                    handshakeFrames += bytes
                } else {
                    deviceBytesOnWire += bytes.size
                    backlog += bytes.size
                    maxBacklog = maxOf(maxBacklog, backlog)
                    toAgent.trySend(bytes)
                }
                return true
            }

            override fun queueSize(): Long = 0

            override fun close(code: Int, reason: String) = Unit
        }

        private val events = object : SecureConnectionEvents {
            override fun onOpen() = Unit

            override fun onMessage(message: ByteArray) {
                deviceReceived += message
            }

            override fun onEnd(end: SecureEnd) {
                ends += end
            }
        }

        val connection = SecureConnection(
            SecureConnectionParams(
                purpose = Purpose.SESSION_IO,
                agentId = AGENT,
                sessionId = SESSION,
                deviceKey = X25519KeyPair.generate(),
                agentKey = agent.publicKey,
                hello = DeviceHello("Pixel 9"),
                deviceId = "0f8fad5b-d9cb-469f-a165-70867728950e",
            ),
            transport,
            events,
            scope.backgroundScope,
            nowMs = { scope.testScheduler.currentTime },
        )

        private fun now() = scope.testScheduler.currentTime

        /** The handshake and the first records at once, then the slow link. */
        fun open() {
            connection.start()
            connection.onFrame(
                agent.answer(handshakeFrames[0], buildPrologue(Purpose.SESSION_IO, AGENT, SESSION)).toByteString(),
            )
            scope.testScheduler.runCurrent()
            agent.channel.open(handshakeFrames[1])
            agentPut(agent.channel.seal("""{"ok":true}""".toByteArray()).single())
            scope.testScheduler.runCurrent()
            linkOpen = true
            scope.backgroundScope.launch {
                for (frame in toAgent) {
                    delay(linkMs(frame.size))
                    backlog -= frame.size
                    agentReads(frame)
                }
            }
            scope.backgroundScope.launch {
                for (record in toDevice) {
                    delay(linkMs(record.size))
                    connection.onFrame(record.toByteString())
                }
            }
            if (agentConfirms) {
                scope.backgroundScope.launch {
                    while (true) {
                        delay(30_000)
                        agentPing()
                    }
                }
            }
        }

        // One ordered link: a record that the agent sealed goes out before its next seal.
        private fun agentPut(record: ByteArray) {
            agentSent += Sent(record.size, now())
            if (linkOpen) toDevice.trySend(record) else connection.onFrame(record.toByteString())
        }

        private fun agentPing() {
            agentReceivedSincePing = 0
            agentPut(agent.channel.ping())
        }

        // The receiver rule of the contract, on the agent side.
        private fun agentReads(frame: ByteArray) {
            agent.channel.open(frame)?.let { agentReceived += it }
            agentReceivedSincePing += frame.size
            if (agentConfirms && agentReceivedSincePing >= FLOW_ACK_STEP_BYTES) agentPing()
        }

        private fun noteAgentUnconfirmed(): Long {
            val unconfirmed = agentSent.drop(agent.channel.recordsAcked.toInt())
            val bytes = unconfirmed.sumOf { it.size.toLong() }
            maxAgentUnconfirmedBytes = maxOf(maxAgentUnconfirmedBytes, bytes)
            unconfirmed.firstOrNull()?.let { maxAgentUnconfirmedMs = maxOf(maxAgentUnconfirmedMs, now() - it.at) }
            return bytes
        }

        /** The sender rule of the contract, on the agent side: one fragment at a time, inside the window. */
        fun agentSends(message: ByteArray) = scope.backgroundScope.launch {
            val records = agent.channel.sealEach(message)
            while (records.hasNext()) {
                while (noteAgentUnconfirmed() >= FLOW_WINDOW_BYTES) delay(5)
                agentPut(records.next())
            }
        }

        private fun linkMs(bytes: Int): Long = bytes * 1000L / LINK_BYTES_PER_SECOND
    }

    private fun message(): ByteArray = ByteArray(MAX_MESSAGE_LEN) { (it % 251).toByte() }

    @Test
    fun aMessageOf16MiB_toTheAgent_overASlowLink_completesWithNoTimeoutClose() = runTest(timeout = 120.seconds) {
        val h = Harness(this)
        h.open()
        val message = message()

        assertTrue(h.connection.send(message))
        // 16 MiB at 100 KiB/s take about 164 seconds: longer than the 90-second limit of one record.
        advanceTimeBy(200_000)
        runCurrent()

        assertTrue(h.ends.toString(), h.ends.isEmpty())
        assertArrayEquals(message, h.agentReceived.single())
        // The device never had more than the window, the record that filled it and a ping on the way.
        assertTrue("backlog ${h.maxBacklog}", h.maxBacklog <= FLOW_WINDOW_BYTES + MAX_RECORD_LEN + PING_RECORD_LEN)
    }

    @Test
    fun aMessageOf16MiB_fromTheAgent_overASlowLink_isConfirmedInSteps_andCompletes() = runTest(timeout = 120.seconds) {
        val h = Harness(this)
        h.open()
        val message = message()

        h.agentSends(message)
        advanceTimeBy(200_000)
        runCurrent()

        assertTrue(h.ends.toString(), h.ends.isEmpty())
        assertArrayEquals(message, h.deviceReceived.single())
        // The device confirmed each step at once: the agent's oldest record never came near its 90-second limit.
        assertTrue("unconfirmed for ${h.maxAgentUnconfirmedMs} ms", h.maxAgentUnconfirmedMs < 30_000)
        assertTrue(
            "unconfirmed ${h.maxAgentUnconfirmedBytes}",
            h.maxAgentUnconfirmedBytes <= FLOW_WINDOW_BYTES + MAX_RECORD_LEN + PING_RECORD_LEN,
        )
    }

    @Test
    fun aPeerThatNeverConfirms_getsNoMoreThanTheWindow_andTheTimeoutCloseAfter90Seconds() = runTest(timeout = 120.seconds) {
        val h = Harness(this, agentConfirms = false)
        h.open()

        assertTrue(h.connection.send(message()))
        advanceTimeBy(89_000)
        runCurrent()

        assertTrue(h.ends.isEmpty())
        // The message records stop at the window. The two 30-second pings still went out.
        assertTrue("on the wire ${h.deviceBytesOnWire}", h.deviceBytesOnWire <= FLOW_WINDOW_BYTES + MAX_RECORD_LEN + 2 * PING_RECORD_LEN)
        assertTrue(h.deviceBytesOnWire >= FLOW_WINDOW_BYTES)

        advanceTimeBy(2_000)
        runCurrent()

        assertEquals(listOf<SecureEnd>(SecureEnd.Timeout), h.ends)
    }

    private companion object {
        const val AGENT = "agent-1"
        const val SESSION = "session-1"
        const val LINK_BYTES_PER_SECOND = 102_400

        // The kind byte, the 8-byte count and the 16-byte tag.
        const val PING_RECORD_LEN = 25
    }
}
